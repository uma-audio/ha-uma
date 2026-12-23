"""Exercise an Assist satellite through Home Assistant's actual pipeline entry point."""

import asyncio
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest
from homeassistant.components import tts
from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
from homeassistant.components.assist_satellite import AssistSatelliteEntityFeature
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from py_uma import (
    AckStatus,
    CommandRejected,
    CommandUncertain,
    MediaKind,
    MediaState,
    MediaStatus,
    NodeUnavailable,
    VoiceRun,
)
from yarl import URL

from custom_components.uma.media import DATA_PROXY

from .conftest import NODE_ID

SATELLITE = "assist_satellite.kitchen"
PRIVACY = "binary_sensor.kitchen_microphone_privacy"
PIPELINE = (
    "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream"
)


@pytest.fixture
def panel(snapshot):
    """The speaker identifies its microphone panel after startup."""
    info = replace(snapshot.catalog.info, voice_port=4012, catalog_revision=2)
    return replace(
        snapshot,
        catalog=replace(snapshot.catalog, info=info),
        microphone_privacy=False,
    )


@pytest.fixture
def wakes(client):
    """Deliver one wake at a time until the subscription is cancelled."""
    queue = asyncio.Queue()

    async def listen(node_id, handler, *, on_connected):
        assert node_id == NODE_ID
        on_connected()
        while True:
            run = await queue.get()
            try:
                await handler(run)
            finally:
                queue.task_done()

    client.listen_voice.side_effect = listen
    return queue


def wake():
    async def audio():
        yield b"\x00\x80" * 256

    run = Mock(spec=VoiceRun)
    run.wake_word = "Hey Jarvis"
    run.audio.side_effect = audio
    return run


async def request_voice_input(hass):
    await hass.services.async_call(
        "uma", "request_voice_input", target={"entity_id": SATELLITE}, blocking=True
    )


async def ask_question(hass, **options):
    return await hass.services.async_call(
        "assist_satellite",
        "ask_question",
        {
            "entity_id": SATELLITE,
            "question_media_id": "https://example.org/question.mp3",
            "preannounce": False,
            **options,
        },
        blocking=True,
        return_response=True,
    )


async def test_dynamic_support_and_privacy(
    hass, setup_speaker, snapshot, panel, updates, client, wakes
):
    await setup_speaker(snapshot)
    assert hass.states.get(SATELLITE) is None
    assert hass.states.get(PRIVACY) is None
    updates.put_nowait(replace(panel, microphone_privacy=True))
    await hass.async_block_till_done()
    assert hass.states.get(PRIVACY).state == STATE_ON
    assert hass.states.get(SATELLITE).state == STATE_UNAVAILABLE
    await request_voice_input(hass)
    client.request_voice_input.assert_not_called()
    client.listen_voice.assert_not_called()

    updates.put_nowait(panel)
    await hass.async_block_till_done()
    assert hass.states.get(PRIVACY).state == STATE_OFF
    assert hass.states.get(SATELLITE).state == "idle"
    client.listen_voice.assert_awaited_once()

    updates.put_nowait(replace(panel, microphone_privacy=None))
    await hass.async_block_till_done()
    assert hass.states.get(PRIVACY).state == STATE_UNAVAILABLE
    assert hass.states.get(SATELLITE).state == STATE_UNAVAILABLE
    await request_voice_input(hass)
    client.request_voice_input.assert_not_called()

    updates.put_nowait(panel)
    await hass.async_block_till_done()
    assert client.listen_voice.await_count == 2


@pytest.mark.parametrize("requested", [False, True])
async def test_voice_capture_and_local_tts(
    hass, setup_speaker, panel, client, wakes, requested
):
    await setup_speaker(panel)
    run = wake()
    url = "http://192.0.2.2:8123/api/tts_proxy/reply.wav"

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        assert kwargs["wake_word_phrase"] == (None if requested else "Hey Jarvis")
        assert kwargs["start_stage"] is PipelineStage.STT
        assert kwargs["end_stage"] is PipelineStage.TTS
        assert kwargs["satellite_id"] == SATELLITE
        assert kwargs["stt_metadata"].sample_rate == 16000
        assert kwargs["tts_audio_output"] == {
            "preferred_format": "wav",
            "preferred_sample_rate": 48000,
            "preferred_sample_channels": 1,
            "preferred_sample_bytes": 2,
        }
        event_callback(PipelineEvent(PipelineEventType.STT_START))
        assert hass.states.get(SATELLITE).state == "listening"
        assert await anext(stt_stream) == b"\x00\x80" * 256
        event_callback(PipelineEvent(PipelineEventType.STT_VAD_END))
        run.stop.assert_called_once()
        event_callback(PipelineEvent(PipelineEventType.INTENT_START))
        assert hass.states.get(SATELLITE).state == "processing"
        event_callback(PipelineEvent(PipelineEventType.TTS_START))
        event_callback(
            PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"url": url}})
        )
        event_callback(PipelineEvent(PipelineEventType.RUN_END))

    async def finished(operation):
        assert hass.states.get(SATELLITE).state == "responding"
        assert operation.kind is MediaKind.ANNOUNCEMENT
        client.announce.assert_awaited_once_with(
            NODE_ID, url, operation_id=operation.operation_id
        )
        return MediaStatus(operation, MediaState.FINISHED, 24000)

    client.media_status.side_effect = finished
    with patch(PIPELINE, pipeline):
        if requested:
            run.wake_word = ""
            client.request_voice_input.side_effect = lambda node_id: wakes.put_nowait(
                run
            )
            await request_voice_input(hass)
            client.request_voice_input.assert_awaited_once_with(NODE_ID)
            client.listen_voice.assert_awaited_once()
        else:
            wakes.put_nowait(run)
            client.request_voice_input.assert_not_called()
        await asyncio.wait_for(wakes.join(), 2)

    client.media_status.assert_awaited_once()
    client.stop_media.assert_not_called()
    assert hass.states.get(SATELLITE).state == "idle"


@pytest.mark.parametrize(
    "error",
    [
        CommandRejected(
            NODE_ID, AckStatus.FAILED, detail="Speaker rejected voice input"
        ),
        CommandUncertain(NODE_ID, detail="Voice input request timed out"),
        NodeUnavailable(NODE_ID),
    ],
)
async def test_request_failure_does_not_start_assist(
    hass, setup_speaker, panel, client, wakes, error
):
    await setup_speaker(panel)
    client.request_voice_input.side_effect = error
    with patch(PIPELINE) as pipeline:
        with pytest.raises(HomeAssistantError, match=str(error)):
            await request_voice_input(hass)
        pipeline.assert_not_called()
    assert hass.states.get(SATELLITE).state == "idle"
    client.request_voice_input.assert_awaited_once_with(NODE_ID)


async def test_start_conversation(hass, setup_speaker, panel, client, wakes):
    """Finish the chime and TTS before passing the reply to the conversation agent."""
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    assert (
        hass.states.get(SATELLITE).attributes["supported_features"]
        & AssistSatelliteEntityFeature.START_CONVERSATION
    )
    run = wake()
    run.wake_word = ""
    proxy = hass.data[DATA_PROXY]
    finished = []

    async def status(operation):
        assert operation.kind is MediaKind.ANNOUNCEMENT
        url = URL(client.announce.await_args.args[1])
        assert url.path.startswith("/api/uma/media/") and "authSig" in url.query
        client.announce.assert_awaited_with(
            NODE_ID, str(url), operation_id=operation.operation_id
        )
        finished.append(operation)
        return MediaStatus(operation, MediaState.FINISHED, 24000)

    async def request(node_id):
        assert node_id == NODE_ID
        assert len(finished) == 2 and finished[0] != finished[1]
        wakes.put_nowait(run)

    client.media_status.side_effect = status
    client.request_voice_input.side_effect = request
    stream = Mock(url="/api/tts_proxy/prompt.wav", token="prompt")
    with (
        patch("homeassistant.components.assist_satellite.entity.async_get_pipeline"),
        patch.object(tts, "async_resolve_engine", return_value="tts.test"),
        patch.object(tts, "async_create_stream", return_value=stream),
        patch.object(
            tts, "generate_media_source_id", return_value="media-source://tts/test"
        ),
        patch.object(proxy, "prepare", wraps=proxy.prepare) as prepare,
        patch(PIPELINE) as pipeline,
    ):
        await hass.services.async_call(
            "assist_satellite",
            "start_conversation",
            {"start_message": "Turn off the lights?", "extra_system_prompt": "Kitchen"},
            target={"entity_id": SATELLITE},
            blocking=True,
        )
        await asyncio.wait_for(wakes.join(), 2)

    stream.async_set_message.assert_called_once_with("Turn off the lights?")
    assert [URL(call.args[2]).path for call in prepare.call_args_list] == [
        "/api/assist_satellite/static/preannounce.mp3",
        "/api/tts_proxy/prompt.wav",
    ]
    assert not proxy._streams
    client.request_voice_input.assert_awaited_once_with(NODE_ID)
    pipeline.assert_awaited_once()
    assert pipeline.await_args.kwargs["conversation_extra_system_prompt"] == "Kitchen"
    assert pipeline.await_args.kwargs["end_stage"] is PipelineStage.TTS


async def test_ask_question(hass, setup_speaker, panel, client, wakes):
    """Home Assistant uses the requested wake for transcription and answer matching."""
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    run = wake()
    run.wake_word = ""

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        assert kwargs["start_stage"] is kwargs["end_stage"] is PipelineStage.STT
        assert kwargs["wake_word_phrase"] is None
        await anext(stt_stream)
        event_callback(PipelineEvent(PipelineEventType.STT_START))
        event_callback(
            PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "yes"}})
        )
        event_callback(PipelineEvent(PipelineEventType.RUN_END))

    client.media_status.side_effect = lambda op: MediaStatus(
        op, MediaState.FINISHED, 24000
    )
    client.request_voice_input.side_effect = lambda node_id: wakes.put_nowait(run)
    with patch(PIPELINE, pipeline):
        answer = await asyncio.wait_for(
            ask_question(hass, answers=[{"id": "confirm", "sentences": ["yes"]}]), 2
        )
        await asyncio.wait_for(wakes.join(), 2)
    assert answer == {"id": "confirm", "sentence": "yes", "slots": {}}
    client.announce.assert_awaited_once()
    client.request_voice_input.assert_awaited_once_with(NODE_ID)
    run.stop.assert_called_once()
    assert hass.states.get(SATELLITE).state == "idle"


@pytest.mark.parametrize("state", [MediaState.FAILED, MediaState.CANCELLED])
async def test_prompt_failed(hass, setup_speaker, panel, client, wakes, state):
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    client.media_status.side_effect = lambda op: MediaStatus(op, state, 0)
    with pytest.raises(HomeAssistantError, match=state.value):
        await ask_question(hass, preannounce=True)
    client.announce.assert_awaited_once()
    client.request_voice_input.assert_not_called()
    assert not hass.data[DATA_PROXY]._streams


async def test_privacy_during_prompt(
    hass, setup_speaker, panel, client, updates, wakes
):
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    playing = asyncio.Event()

    async def status(operation):
        playing.set()
        await asyncio.Future()

    client.media_status.side_effect = status
    question = asyncio.create_task(ask_question(hass))
    await asyncio.wait_for(playing.wait(), 2)
    with patch(PIPELINE) as pipeline:
        wakes.put_nowait(wake())
        await asyncio.wait_for(wakes.join(), 2)
        pipeline.assert_not_called()
    updates.put_nowait(replace(panel, microphone_privacy=True))
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(question, 2)
    client.stop_media.assert_awaited_once_with(client.media_status.call_args.args[0])
    client.request_voice_input.assert_not_called()
    assert not hass.data[DATA_PROXY]._streams


async def test_privacy_during_answer(
    hass, setup_speaker, panel, client, updates, wakes
):
    """An abort before the pipeline sends RUN_END must release the question action."""
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    run = wake()
    run.wake_word = ""

    async def pipeline(hass, *, event_callback, **kwargs):
        event_callback(PipelineEvent(PipelineEventType.STT_START))
        updates.put_nowait(replace(panel, microphone_privacy=True))
        await asyncio.Future()

    client.media_status.side_effect = lambda op: MediaStatus(
        op, MediaState.FINISHED, 24000
    )
    client.request_voice_input.side_effect = lambda node_id: wakes.put_nowait(run)
    with patch(PIPELINE, pipeline), pytest.raises(HomeAssistantError):
        await asyncio.wait_for(ask_question(hass), 2)
    assert hass.states.get(SATELLITE).state == STATE_UNAVAILABLE


async def test_cancel_question_during_answer(hass, setup_speaker, panel, client, wakes):
    """Cancelling the question stops its microphone and leaves the listener ready."""
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    run = wake()
    run.wake_word = ""
    listening = asyncio.Event()
    cancelled = asyncio.Event()

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        assert kwargs["end_stage"] is PipelineStage.STT
        event_callback(PipelineEvent(PipelineEventType.STT_START))
        await anext(stt_stream)
        listening.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    client.media_status.side_effect = lambda op: MediaStatus(
        op, MediaState.FINISHED, 24000
    )
    client.request_voice_input.side_effect = lambda node_id: wakes.put_nowait(run)
    with patch(PIPELINE, pipeline):
        action = asyncio.create_task(ask_question(hass))
        await asyncio.wait_for(listening.wait(), 2)
        action.cancel()
        with pytest.raises(asyncio.CancelledError):
            await action
        await asyncio.wait_for(wakes.join(), 2)
    assert cancelled.is_set()
    run.stop.assert_called_once()

    with patch(PIPELINE) as next_pipeline:
        wakes.put_nowait(wake())
        await asyncio.wait_for(wakes.join(), 2)
    assert next_pipeline.await_args.kwargs["end_stage"] is PipelineStage.TTS
    client.listen_voice.assert_awaited_once()


async def test_cancelled_prompt_does_not_affect_local_wake(
    hass, setup_speaker, panel, client, wakes
):
    hass.config.internal_url = "http://ha.example:8123"
    await setup_speaker(panel)
    playing = asyncio.Event()

    async def status(operation):
        playing.set()
        await asyncio.Future()

    client.media_status.side_effect = status
    with patch("homeassistant.components.assist_satellite.entity.async_get_pipeline"):
        action = asyncio.create_task(
            hass.services.async_call(
                "assist_satellite",
                "start_conversation",
                {
                    "start_media_id": "https://example.org/prompt.mp3",
                    "extra_system_prompt": "Kitchen",
                },
                target={"entity_id": SATELLITE},
                blocking=True,
            )
        )
        await asyncio.wait_for(playing.wait(), 2)
        action.cancel()
        with pytest.raises(asyncio.CancelledError):
            await action

    client.stop_media.assert_awaited_once_with(client.media_status.call_args.args[0])
    client.request_voice_input.assert_not_called()
    with patch(PIPELINE) as pipeline:
        wakes.put_nowait(wake())
        await asyncio.wait_for(wakes.join(), 2)
    assert pipeline.await_args.kwargs["conversation_extra_system_prompt"] is None


@pytest.mark.parametrize("cause", ["private", "unavailable", "unload"])
async def test_abort_during_capture(
    hass, entry, setup_speaker, panel, client, updates, wakes, cause
):
    await setup_speaker(panel)
    listening = asyncio.Event()
    cancelled = asyncio.Event()

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        event_callback(PipelineEvent(PipelineEventType.STT_START))
        await anext(stt_stream)
        listening.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    with patch(PIPELINE, pipeline):
        wakes.put_nowait(wake())
        await asyncio.wait_for(listening.wait(), 2)
        if cause == "unload":
            assert await hass.config_entries.async_unload(entry.entry_id)
        else:
            updates.put_nowait(
                NodeUnavailable(NODE_ID)
                if cause == "unavailable"
                else replace(panel, microphone_privacy=True)
            )
        await asyncio.wait_for(cancelled.wait(), 2)
        await asyncio.wait_for(wakes.join(), 2)

    assert hass.states.get(SATELLITE).state == STATE_UNAVAILABLE
    client.announce.assert_not_called()


async def test_privacy_stops_only_own_reply(
    hass, setup_speaker, panel, client, updates, wakes
):
    await setup_speaker(panel)
    playing = asyncio.Event()

    async def pipeline(hass, *, event_callback, **kwargs):
        event_callback(PipelineEvent(PipelineEventType.TTS_START))
        event_callback(
            PipelineEvent(
                PipelineEventType.TTS_END,
                {"tts_output": {"url": "http://192.0.2.2/speech.wav"}},
            )
        )
        event_callback(PipelineEvent(PipelineEventType.RUN_END))

    async def status(operation):
        playing.set()
        await asyncio.Future()

    client.media_status.side_effect = status
    with patch(PIPELINE, pipeline):
        wakes.put_nowait(wake())
        await asyncio.wait_for(playing.wait(), 2)
        updates.put_nowait(replace(panel, microphone_privacy=True))
        await asyncio.wait_for(wakes.join(), 2)

    client.stop_media.assert_awaited_once_with(client.media_status.call_args.args[0])
    client.player_command.assert_not_called()
    assert hass.states.get(PRIVACY).state == STATE_ON


async def test_occupied_subscription_backs_off(
    hass, setup_speaker, panel, client, updates
):
    client.listen_voice.side_effect = NodeUnavailable(NODE_ID)
    await setup_speaker(panel)
    updates.put_nowait(panel)
    await hass.async_block_till_done()
    client.listen_voice.assert_awaited_once()
    assert hass.states.get(SATELLITE).state == STATE_UNAVAILABLE
    assert hass.states.get(PRIVACY).state == STATE_OFF
