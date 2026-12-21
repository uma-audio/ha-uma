"""Shared fixtures for the Uma integration."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from py_uma import (
    MediaFormat,
    NodeSnapshot,
    PlayerAction,
    PlayerState,
    SpeakerCatalog,
    SpeakerInfo,
    SpeakerPlayback,
    SpeakerSnapshot,
    UmaClient,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.uma.const import DOMAIN

NODE_ID = 0x1234
CLIENT_ID = 0x5678
HOST = "192.0.2.1"
PORT = 4011


@pytest.fixture(autouse=True)
async def enable_uma(hass: HomeAssistant, enable_custom_integrations) -> None:
    """Load Uma and the core entity exposure registry used by Assist."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create a configured but unloaded speaker."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kitchen",
        unique_id=f"{NODE_ID:016x}",
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_CLIENT_ID: f"{CLIENT_ID:016x}",
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def snapshot() -> SpeakerSnapshot:
    """Create an idle speaker with all player capabilities."""
    info = SpeakerInfo(
        node_id=NODE_ID,
        manufacturer="Uma Audio",
        model="Uma One",
        player_actions=tuple(PlayerAction),
        formats=(
            MediaFormat("flac", 48000, 2, 16, False),
            MediaFormat("wav", 48000, 2, 16, False),
            MediaFormat("wav", 48000, 1, 16, True),
        ),
        catalog_revision=1,
    )
    return SpeakerSnapshot(
        node_id=NODE_ID,
        catalog=SpeakerCatalog(info, {}),
        player=PlayerState(SpeakerPlayback.IDLE, 0.3, False),
        values={},
        received_at=1.0,
    )


@pytest.fixture
def updates() -> asyncio.Queue[SpeakerSnapshot | Exception]:
    """Push a new sample or a subscription failure into the mocked client."""
    return asyncio.Queue()


@pytest.fixture
def client(
    snapshot: SpeakerSnapshot, updates: asyncio.Queue[SpeakerSnapshot | Exception]
) -> Generator[MagicMock]:
    """Mock the public py-uma API for setup and config flows."""

    async def watch_speaker(node_id: int) -> AsyncIterator[SpeakerSnapshot]:
        while True:
            update = await updates.get()
            if isinstance(update, Exception):
                raise update
            yield update

    with (
        patch(
            "custom_components.uma.coordinator.UmaClient", autospec=UmaClient
        ) as factory,
        patch("custom_components.uma.config_flow.UmaClient", factory),
    ):
        client = factory.return_value
        client.__aenter__.return_value = client
        client.installation_id = CLIENT_ID
        client.connect.return_value = NodeSnapshot(NODE_ID, name="Kitchen")
        client.get_node.return_value = client.connect.return_value
        client.speaker_info.return_value = snapshot.catalog.info
        client.player_state.return_value = snapshot.player
        client.watch_speaker.side_effect = watch_speaker
        yield client


@pytest.fixture
def setup_speaker(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: MagicMock,
    updates: asyncio.Queue[SpeakerSnapshot | Exception],
) -> Callable[[SpeakerSnapshot], Awaitable[None]]:
    """Load an entry with its first sample."""

    async def setup(first: SpeakerSnapshot) -> None:
        updates.put_nowait(first)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return setup
