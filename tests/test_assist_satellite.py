"""Exercise an Assist satellite through Home Assistant's actual pipeline entry point."""

import asyncio
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest
from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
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
