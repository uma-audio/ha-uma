"""Uma speaker playback and announcements."""

import asyncio
from typing import Any

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_ANNOUNCE,
    ATTR_MEDIA_ENQUEUE,
    ATTR_MEDIA_EXTRA,
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import PlayerAction, SpeakerPlayback, UmaError

from .const import DOMAIN
from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .media import DATA_PROXY, MediaSlot

PARALLEL_UPDATES = 1

_STATES = {
    SpeakerPlayback.IDLE: MediaPlayerState.IDLE,
    SpeakerPlayback.PAUSED: MediaPlayerState.PAUSED,
    SpeakerPlayback.PLAYING: MediaPlayerState.PLAYING,
    SpeakerPlayback.BUFFERING: MediaPlayerState.PLAYING,
    SpeakerPlayback.ANNOUNCING: MediaPlayerState.PLAYING,
}

_FEATURES = {
    PlayerAction.PLAY: MediaPlayerEntityFeature.PLAY,
    PlayerAction.PAUSE: MediaPlayerEntityFeature.PAUSE,
    PlayerAction.STOP: MediaPlayerEntityFeature.STOP,
    PlayerAction.SET_VOLUME: MediaPlayerEntityFeature.VOLUME_SET,
    PlayerAction.SET_MUTED: MediaPlayerEntityFeature.VOLUME_MUTE,
    PlayerAction.PLAY_URL: MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA,
    PlayerAction.ANNOUNCE: MediaPlayerEntityFeature.MEDIA_ANNOUNCE,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the speaker's player."""
    async_add_entities([UmaMediaPlayer(entry.runtime_data)])


class UmaMediaPlayer(UmaEntity, MediaPlayerEntity):
    """The speaker's reported playback and local volume."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_name = None
    _attr_volume_step = 0.05

    def __init__(self, coordinator: UmaCoordinator) -> None:
        super().__init__(coordinator, "speaker")
        self._player = coordinator.data.player
        self._proxy = coordinator.hass.data[DATA_PROXY]
        self._slots: dict[bool, MediaSlot] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Home Assistant can add the same entity again after a rename.
        self._slots = {
            False: MediaSlot(announcement=False),
            True: MediaSlot(announcement=True),
        }
        task = self.hass.async_create_background_task(
            self._watch_player(), f"Uma playback {self.entity_id}"
        )
        self.async_on_remove(task.cancel)
        self.async_on_remove(self._remove_player)

    @callback
    def _remove_player(self) -> None:
        for slot in self._slots.values():
            self._proxy.stop(slot)
        self._slots.clear()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._player = self.coordinator.data.player
        super()._handle_coordinator_update()

    async def _watch_player(self) -> None:
        """Catch short clips between snapshots without queuing reads behind commands."""
        coordinator = self.coordinator
        while True:
            await asyncio.sleep(0.25)
            if not coordinator.last_update_success or (
                self.parallel_updates and self.parallel_updates.locked()
            ):
                continue
            previous = coordinator.data
            try:
                player = await coordinator.client.player_state(
                    coordinator.node_id, timeout=0.2
                )
            except UmaError, OSError:
                continue
            if (
                coordinator.last_update_success
                and coordinator.data is previous
                and player != self._player
            ):
                self._player = player
                self.async_write_ha_state()

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Expose the current speaker's advertised controls."""
        actions = self.coordinator.data.catalog.info.player_actions
        features = MediaPlayerEntityFeature(0)
        for action, feature in _FEATURES.items():
            if action in actions:
                features |= feature
        if PlayerAction.VOLUME_UP in actions and PlayerAction.VOLUME_DOWN in actions:
            features |= MediaPlayerEntityFeature.VOLUME_STEP
        return features

    @property
    def available(self) -> bool:
        return super().available and self.state is not None

    @property
    def state(self) -> MediaPlayerState | None:
        return _STATES.get(self._player.playback)

    @property
    def volume_level(self) -> float:
        return self._player.volume

    @property
    def is_volume_muted(self) -> bool:
        return self._player.muted

    async def _send(self, action: PlayerAction, **kwargs: Any) -> None:
        if not self._slots:
            return
        coordinator = self.coordinator
        if action not in coordinator.data.catalog.info.player_actions:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unsupported_media_action"
            )
        await self.async_command(
            coordinator.client.player_command(coordinator.node_id, action, **kwargs)
        )

    async def async_set_volume_level(self, volume: float) -> None:
        await self._send(PlayerAction.SET_VOLUME, volume=volume)

    async def async_mute_volume(self, mute: bool) -> None:
        await self._send(PlayerAction.SET_MUTED, muted=mute)

    async def async_volume_up(self) -> None:
        if PlayerAction.VOLUME_UP in self.coordinator.data.catalog.info.player_actions:
            await self._send(PlayerAction.VOLUME_UP)
        else:
            await super().async_volume_up()

    async def async_volume_down(self) -> None:
        if (
            PlayerAction.VOLUME_DOWN
            in self.coordinator.data.catalog.info.player_actions
        ):
            await self._send(PlayerAction.VOLUME_DOWN)
        else:
            await super().async_volume_down()

    async def async_media_play(self) -> None:
        await self._send(PlayerAction.PLAY)

    async def async_media_pause(self) -> None:
        await self._send(PlayerAction.PAUSE)

    async def async_media_stop(self) -> None:
        slots = self._slots
        await self._send(PlayerAction.STOP)
        for slot in slots.values():
            self._proxy.stop(slot)

    async def async_stop_announcement(self) -> None:
        """Stop the local announcement without stopping music."""
        slots = self._slots
        await self._send(PlayerAction.STOP_ANNOUNCEMENT)
        if slots:
            self._proxy.stop(slots[True])

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Resolve media sources and send a playable URL to the speaker."""
        slots = self._slots
        if kwargs.get(ATTR_MEDIA_ENQUEUE) not in (None, MediaPlayerEnqueue.REPLACE):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unsupported_enqueue"
            )
        if media_source.is_media_source_id(media_id):
            media = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id = media.url

        if not slots:
            return
        announcement = kwargs.get(ATTR_MEDIA_ANNOUNCE, False)
        action = PlayerAction.ANNOUNCE if announcement else PlayerAction.PLAY_URL
        with self._proxy.prepare(
            slots[announcement],
            self.coordinator.data.catalog.info,
            media_id,
            bypass=kwargs.get(ATTR_MEDIA_EXTRA, {}).get("bypass_proxy") is True,
        ) as playable:
            await self._send(action, url=playable)
