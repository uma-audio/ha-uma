"""Run Home Assistant Assist on local and requested Uma wakes."""

import asyncio
import logging
from contextlib import suppress
from uuid import uuid4

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
    AssistSatelliteWakeWord,
    SatelliteBusyError,
)
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import MediaKind, MediaOperation, MediaState, UmaError, VoiceRun

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .features import async_setup_when
from .media import DATA_PROXY, MediaSlot

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Expose Assist only on voice-capable hardware."""
    async_setup_when(
        entry,
        async_add_entities,
        UmaSatellite,
        lambda sample: bool(sample.catalog.info.voice_port),
    )


class UmaSatellite(UmaEntity, AssistSatelliteEntity):
    """One subscription to the speaker's voice stream."""

    _attr_name = None
    _attr_supported_features = AssistSatelliteEntityFeature.START_CONVERSATION

    def __init__(self, coordinator: UmaCoordinator) -> None:
        super().__init__(coordinator, "assist")
        self._attr_tts_options = {
            tts.ATTR_PREFERRED_FORMAT: "wav",
            tts.ATTR_PREFERRED_SAMPLE_RATE: 48000,
            tts.ATTR_PREFERRED_SAMPLE_CHANNELS: 1,
            tts.ATTR_PREFERRED_SAMPLE_BYTES: 2,
        }
        self._listener: asyncio.Task[None] | None = None
        self._connected = False
        self._prompt: asyncio.Task[None] | None = None
        self._run: VoiceRun | None = None
        self._reply: str | None = None

    @property
    def _can_listen(self) -> bool:
        sample = self.coordinator.data
        return (
            super().available
            and bool(sample.catalog.info.voice_port)
            and sample.microphone_privacy is False
        )

    @property
    def available(self) -> bool:
        return self._connected and self._can_listen

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._update_subscription()

    async def async_will_remove_from_hass(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.wait([self._listener])
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_subscription()
        super()._handle_coordinator_update()

    @callback
    def _update_subscription(self) -> None:
        if self._listener is not None and not self._listener.done():
            if not self._can_listen and not self._listener.cancelling():
                self._listener.cancel()
        elif self._can_listen:
            self._listener = self.coordinator.config_entry.async_create_background_task(
                self.hass, self._listen(), f"Uma Assist {self.entity_id}"
            )

    @callback
    def _on_connected(self) -> None:
        self._connected = True
        self.async_write_ha_state()

    async def _listen(self) -> None:
        """Back off if another client owns the subscription."""
        delay = 5
        while self._can_listen:
            try:
                await self.coordinator.client.listen_voice(
                    self.coordinator.node_id,
                    self._on_wake,
                    on_connected=self._on_connected,
                )
            except UmaError, OSError:
                _LOGGER.debug(
                    "Uma Assist connection unavailable for %s", self.entity_id
                )
            finally:
                if self._connected:
                    delay = 5
                    self._connected = False
                    self.async_write_ha_state()
                    if self._prompt is not None:
                        self._prompt.cancel()
                        await asyncio.wait([self._prompt])
                    self._end_unanswered_question()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    @callback
    def _end_unanswered_question(self) -> None:
        # A speaker abort can cancel the pipeline before HA emits RUN_END.
        if (answer := self._ask_question_future) is not None and not answer.done():
            answer.set_result(None)

    async def async_start_conversation(
        self, start_announcement: AssistSatelliteAnnouncement
    ) -> None:
        """Play the prompt for either satellite action, then wake the speaker."""
        if not self.available:
            raise HomeAssistantError("Uma voice input is unavailable")
        if self._run is not None or self._prompt is not None:
            raise SatelliteBusyError

        self._prompt = self.hass.async_create_background_task(
            self._play_prompt(start_announcement), f"Uma prompt {self.entity_id}"
        )
        try:
            try:
                await self.async_command(self._prompt)
            finally:
                self._prompt = None
            await self.async_request_voice_input()
        except asyncio.CancelledError:
            if (task := asyncio.current_task()) and task.cancelling():
                # HA clears the pending conversation on errors, but not cancellation.
                if self._ask_question_future is None:
                    self._conversation_id = self._extra_system_prompt = None
                raise
            raise HomeAssistantError("Uma voice input disconnected") from None

    async def _play_prompt(self, announcement: AssistSatelliteAnnouncement) -> None:
        """Convert the optional chime and the resolved prompt for local playback."""
        proxy = self.hass.data[DATA_PROXY]
        slot = MediaSlot(announcement=True)
        try:
            for url in (announcement.preannounce_media_id, announcement.media_id):
                if url is None:
                    continue
                with proxy.prepare(
                    slot, self.coordinator.data.catalog.info, url, bypass=False
                ) as playable:
                    await self._play_announcement(playable)
        finally:
            proxy.stop(slot)

    async def async_request_voice_input(self) -> None:
        """Ask the speaker to wake on the existing subscription."""
        if not self.available:
            raise HomeAssistantError("Uma voice input is unavailable")
        if self._prompt is not None:
            raise SatelliteBusyError
        await self.async_command(
            self.coordinator.client.request_voice_input(self.coordinator.node_id)
        )

    async def _on_wake(self, run: VoiceRun) -> None:
        if not self.available or self._prompt is not None:
            return
        self._run = run
        self._reply = None
        try:
            if (answer := self._ask_question_future) is not None:
                await self._listen_for_answer(run, answer)
                return
            await self.async_accept_pipeline_from_satellite(
                audio_stream=run.audio(), wake_word_phrase=run.wake_word or None
            )
            if self._reply and self.available:
                await self._play_announcement(
                    async_process_play_media_url(self.hass, self._reply)
                )
        except HomeAssistantError, OSError, UmaError, ValueError:
            _LOGGER.warning("Assist run failed on %s", self.entity_id)
        finally:
            self._end_unanswered_question()
            self._run = None
            self._reply = None
            self.tts_response_finished()

    async def _listen_for_answer(
        self, run: VoiceRun, answer: asyncio.Future[str | None]
    ) -> None:
        """Stop this capture if the automation cancels its question."""
        pipeline = self.hass.async_create_background_task(
            self.async_accept_pipeline_from_satellite(audio_stream=run.audio()),
            f"Uma answer {self.entity_id}",
        )
        try:
            await asyncio.wait((pipeline, answer), return_when=asyncio.FIRST_COMPLETED)
            if answer.cancelled():
                run.stop()
                return
            await pipeline
        finally:
            if not pipeline.done():
                pipeline.cancel()
                await asyncio.wait([pipeline])

    @callback
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Stop capture as soon as speech ends, before waiting for a response."""
        if self._run is None:
            return
        if event.type in (
            PipelineEventType.STT_VAD_END,
            PipelineEventType.STT_END,
            PipelineEventType.ERROR,
        ):
            self._run.stop()
        if event.type is PipelineEventType.ERROR:
            self._reply = None
        if (
            event.type is PipelineEventType.TTS_END
            and event.data
            and (output := event.data.get("tts_output"))
        ):
            self._reply = output["url"]

    async def _play_announcement(self, url: str) -> None:
        """Wait for this physical speaker's announcement to finish."""
        client = self.coordinator.client
        # Keep a handle even if cancellation races the announcement acknowledgment.
        operation = MediaOperation(
            self.coordinator.node_id, uuid4().hex, MediaKind.ANNOUNCEMENT
        )
        try:
            async with asyncio.timeout(55):
                await client.announce(
                    operation.node_id, url, operation_id=operation.operation_id
                )
                while True:
                    status = await client.media_status(operation)
                    if status.state.terminal:
                        break
                    await asyncio.sleep(0.25)
        except BaseException:
            with suppress(UmaError, OSError):
                await client.stop_media(operation)
            raise
        if status.state is not MediaState.FINISHED:
            raise HomeAssistantError(f"Uma announcement {status.state.value}")

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        """The wake word is fixed by the local detector."""
        return AssistSatelliteConfiguration(
            available_wake_words=[
                AssistSatelliteWakeWord("hey_jarvis", "Hey Jarvis", ["en"])
            ],
            active_wake_words=["hey_jarvis"],
            max_active_wake_words=1,
        )

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        if config.active_wake_words != ["hey_jarvis"]:
            raise HomeAssistantError("The speaker has a fixed wake word")
