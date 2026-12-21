"""Test speaker setup, availability and shutdown through Home Assistant."""

import asyncio
from dataclasses import replace
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from py_uma import Endpoint, NodeUnavailable, SpeakerPlayback

from custom_components.uma.const import DOMAIN

from .conftest import CLIENT_ID, HOST, NODE_ID, PORT


async def test_setup_and_unload(
    hass, entry, client, setup_speaker, snapshot, device_registry, entity_registry
):
    """Reuse the installation ID and open exactly one subscription for a device."""
    with patch(
        "custom_components.uma.coordinator.UmaClient", return_value=client
    ) as factory:
        await setup_speaker(snapshot)
    factory.assert_called_once_with(discover=False, installation_id=CLIENT_ID)
    client.connect.assert_awaited_once_with(
        Endpoint(HOST, PORT), expected_node_id=NODE_ID
    )
    client.watch_speaker.assert_called_once_with(NODE_ID)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )
    assert (device.name, device.manufacturer, device.model) == (
        "Kitchen",
        "Uma Audio",
        "Uma One",
    )
    assert device.connections == {(CONNECTION_NETWORK_MAC, "00:00:00:00:12:34")}
    player = entity_registry.async_get("media_player.kitchen")
    assert player.device_id == device.id
    assert player.unique_id == f"{entry.unique_id}_speaker"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("node_id", [1, 0xFEDCBA9876543210])
async def test_non_mac_identity(
    hass, entry, client, setup_speaker, snapshot, device_registry, node_id
):
    """Keep fallback and full-width IDs without assigning a network address."""
    identifier = f"{node_id:016x}"
    hass.config_entries.async_update_entry(entry, unique_id=identifier)
    client.connect.return_value = replace(client.connect.return_value, node_id=node_id)
    info = replace(snapshot.catalog.info, node_id=node_id)
    catalog = replace(snapshot.catalog, info=info)
    await setup_speaker(replace(snapshot, node_id=node_id, catalog=catalog))
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, identifier), entry.entry_id
    )
    assert not device.connections


async def test_first_sample_failure(hass, entry, client, updates):
    """Retry setup without creating any entities until native samples arrive."""
    updates.put_nowait(NodeUnavailable(NODE_ID))
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get("media_player.kitchen") is None
    client.__aexit__.assert_awaited_once()


async def test_reconnect(hass, client, setup_speaker, snapshot, updates):
    """Mark the device unavailable until a new subscription receives fresh data."""
    await setup_speaker(snapshot)
    with patch("custom_components.uma.coordinator._RETRY_DELAY", 0):
        updates.put_nowait(NodeUnavailable(NODE_ID))
        await hass.async_block_till_done()
        assert hass.states.get("media_player.kitchen").state == STATE_UNAVAILABLE
        player = replace(snapshot.player, playback=SpeakerPlayback.PAUSED)
        updates.put_nowait(replace(snapshot, player=player))
        await hass.async_block_till_done()

    assert hass.states.get("media_player.kitchen").state == "paused"
    assert client.watch_speaker.call_count == 2
    assert client.connect.await_count == 2


async def test_shutdown(hass, setup_speaker, snapshot, client):
    """Wait for the client's asynchronous cleanup even without unloading the entry."""
    closed = asyncio.Event()

    async def close(*args):
        await asyncio.sleep(0.01)
        closed.set()

    client.__aexit__.side_effect = close
    await setup_speaker(snapshot)
    await hass.async_stop()
    assert closed.is_set()
