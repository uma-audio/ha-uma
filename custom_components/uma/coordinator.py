"""Share one native speaker subscription across all platforms."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_HOST,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from py_uma import Endpoint, NodeUnavailable, SpeakerSnapshot, UmaClient, UmaError

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_RETRY_DELAY = 5

type UmaConfigEntry = ConfigEntry[UmaCoordinator]


class UmaCoordinator(DataUpdateCoordinator[SpeakerSnapshot]):
    """Receive complete, revision-matched snapshots for one physical speaker."""

    config_entry: UmaConfigEntry

    def __init__(self, hass: HomeAssistant, entry: UmaConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=entry.title)
        assert entry.unique_id is not None
        self.node_id = int(entry.unique_id, 16)
        self.client = UmaClient(
            discover=False, installation_id=int(entry.data[CONF_CLIENT_ID], 16)
        )
        self._endpoint = Endpoint(entry.data[CONF_HOST], entry.data[CONF_PORT])

    async def async_start(self) -> None:
        """Wait for a usable catalog and transfer the stream to the entry."""
        samples = self._snapshots()
        try:
            first = await anext(samples)
        except (UmaError, OSError) as exc:
            raise ConfigEntryNotReady(str(exc)) from exc

        # Firmware packs the station MAC most significant byte first, falling back to 1.
        connections = set()
        if 1 < self.node_id < 1 << 48:
            mac = self.node_id.to_bytes(6, "big").hex(":")
            connections.add((CONNECTION_NETWORK_MAC, mac))
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{self.node_id:016x}")},
            connections=connections,
            name=self.name,
            manufacturer=first.catalog.info.manufacturer,
            model=first.catalog.info.model,
        )
        self.async_set_updated_data(first)
        task = self.config_entry.async_create_background_task(
            self.hass, self._async_listen(samples), f"Uma {self.name}"
        )

        async def async_wait_closed(event: Event) -> None:
            # Home Assistant cancels this task before STOP without waiting for cleanup.
            await asyncio.wait([task])

        self.config_entry.async_on_unload(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_wait_closed)
        )

    async def _async_listen(self, samples: AsyncGenerator[SpeakerSnapshot]) -> None:
        """Close the subscription and client when Home Assistant cancels the task."""
        async with aclosing(samples):
            async for sample in samples:
                self.async_set_updated_data(sample)

    async def _snapshots(self) -> AsyncGenerator[SpeakerSnapshot]:
        async with self.client:
            while True:
                try:
                    node = await self.client.connect(
                        self._endpoint, expected_node_id=self.node_id
                    )
                    self.name = node.name or self.config_entry.title
                    async with aclosing(
                        self.client.watch_speaker(self.node_id)
                    ) as feed:
                        async for sample in feed:
                            yield sample
                    raise NodeUnavailable(self.node_id)
                except (UmaError, OSError) as exc:
                    if self.data is None:
                        raise
                    self.async_set_update_error(exc)
                    await asyncio.sleep(_RETRY_DELAY)
