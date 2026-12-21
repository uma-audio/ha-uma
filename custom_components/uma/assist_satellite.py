"""Run Home Assistant Assist on local and requested Uma wakes."""

import asyncio
import logging
from contextlib import suppress
from uuid import uuid4

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteWakeWord,
)
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import MediaKind, MediaOperation, MediaState, UmaError, VoiceRun

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .features import async_setup_when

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
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def async_request_voice_input(self) -> None:
        """Ask the speaker to wake on the existing subscription."""
        if not self.available:
            raise HomeAssistantError("Uma voice input is unavailable")
        await self.async_command(
            self.coordinator.client.request_voice_input(self.coordinator.node_id)
        )

    async def _on_wake(self, run: VoiceRun) -> None:
        if not self.available:
            return
        self._run = run
        self._reply = None
        try:
            await self.async_accept_pipeline_from_satellite(
                audio_stream=run.audio(), wake_word_phrase=run.wake_word or None
            )
            if self._reply and self.available:
                await self._play_reply(self._reply)
        except HomeAssistantError, OSError, UmaError, ValueError:
            _LOGGER.warning("Assist run failed on %s", self.entity_id)
        finally:
            self._run = None
            self._reply = None
            self.tts_response_finished()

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

    async def _play_reply(self, path: str) -> None:
        """Wait for this physical speaker's announcement to finish."""
        client = self.coordinator.client
        url = async_process_play_media_url(self.hass, path)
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
                        if status.state is not MediaState.FINISHED:
                            _LOGGER.warning("Uma Assist reply %s", status.state.value)
                        return
                    await asyncio.sleep(0.25)
        except BaseException:
            with suppress(UmaError, OSError):
                await client.stop_media(operation)
            raise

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
