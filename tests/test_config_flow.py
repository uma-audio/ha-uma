"""Test Uma setup through manual addresses and Home Assistant discovery."""

from ipaddress import IPv4Address, IPv6Address

import pytest
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST, CONF_PORT
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.loader import async_get_zeroconf
from py_uma import AckStatus, CommandRejected, Endpoint, NodeUnavailable

from custom_components.uma.const import DOMAIN

from .conftest import CLIENT_ID, HOST, NODE_ID, PORT


async def discover(hass, host=HOST, *alternatives, **properties):
    """Advertise a speaker with distinct audio and control ports."""
    address = IPv4Address(host)
    txt = {"v": "4", "cv": "1", "id": f"{NODE_ID:016x}", "ctl": str(PORT), **properties}
    data = ZeroconfServiceInfo(
        ip_address=address,
        ip_addresses=[
            IPv6Address("2001:db8::1"),
            address,
            *map(IPv4Address, alternatives),
        ],
        port=4010,
        hostname="uma.local.",
        type="_conductor._udp.local.",
        name="Kitchen._conductor._udp.local.",
        properties={key: value for key, value in txt.items() if value is not None},
    )
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=data
    )


async def test_user(hass, client, snapshot, updates):
    """Allow retries and check native support before persisting a speaker."""
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    flow_id = result["flow_id"]
    user_input = {CONF_HOST: "kitchen.local"}

    client.connect.side_effect = TimeoutError
    result = await flow.async_configure(flow_id, user_input)
    assert result["errors"] == {"base": "cannot_connect"}

    client.connect.side_effect = None
    client.speaker_info.side_effect = CommandRejected(NODE_ID, AckStatus.BAD_REQUEST)
    result = await flow.async_configure(flow_id, user_input)
    assert result["errors"] == {"base": "unsupported"}

    client.speaker_info.side_effect = None
    updates.put_nowait(snapshot)
    result = await flow.async_configure(flow_id, user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen"
    assert result["result"].unique_id == f"{NODE_ID:016x}"
    assert result["data"] == {
        CONF_HOST: "kitchen.local",
        CONF_PORT: PORT,
        CONF_CLIENT_ID: f"{CLIENT_ID:016x}",
    }
    await hass.async_block_till_done()


async def test_discovery(hass, client, snapshot, updates):
    """Verify the advertised sender and control port before asking for confirmation."""
    services = await async_get_zeroconf(hass)
    assert [
        item["properties"]
        for item in services["_conductor._udp.local."]
        if item["domain"] == DOMAIN
    ] == [{"v": "4", "cv": "1"}]
    result = await discover(hass, ctl="4567")
    assert result["step_id"] == "discovery_confirm"
    client.connect.assert_awaited_once_with(
        Endpoint(HOST, 4567), expected_node_id=NODE_ID
    )
    client.speaker_info.assert_awaited_once_with(NODE_ID)
    client.__aexit__.assert_awaited_once()
    updates.put_nowait(snapshot)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == f"{NODE_ID:016x}"
    assert result["data"][CONF_PORT] == 4567
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "properties",
    [
        {"v": None},
        {"v": "2"},
        {"v": "3"},
        {"v": "04"},
        {"v": "5"},
        {"V": "3"},
        {"cv": None},
        {"cv": "0"},
        {"cv": "01"},
        {"cv": "2"},
        {"CV": "2"},
        {"Cv": "0", "cV": "1"},
        {"ctl": None},
        {"ctl": "65536"},
        {"ctl": "12.5"},
        {"id": "1234"},
        {"id": "0000000000000000"},
    ],
)
async def test_invalid_discovery(hass, client, properties):
    """Reject malformed or incompatible announcements before connecting."""
    result = await discover(hass, **properties)
    assert result["reason"] == "invalid_discovery"
    client.connect.assert_not_awaited()


async def test_rediscovery(hass, entry, client, setup_speaker, snapshot, updates):
    """Only update a saved endpoint after the node ID has been verified."""
    await setup_speaker(snapshot)
    result = await discover(hass)
    assert result["reason"] == "already_configured"
    assert client.connect.await_count == 1

    new_host = "192.0.2.2"
    client.connect.side_effect = NodeUnavailable(NODE_ID)
    result = await discover(hass, new_host, ctl="4444")
    assert result["reason"] == "cannot_connect"
    assert entry.data[CONF_HOST] == HOST

    client.connect.side_effect = None
    updates.put_nowait(snapshot)
    result = await discover(hass, new_host, ctl="4444")
    assert result["reason"] == "already_configured"
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data[CONF_HOST] == new_host
    assert entry.data[CONF_PORT] == 4444
    client.connect.assert_awaited_with(
        Endpoint(new_host, 4444), expected_node_id=NODE_ID
    )
    assert client.watch_speaker.call_count == 2


async def test_address_fallback(hass, client):
    """Try another IPv4 address if one interface cannot be reached."""
    client.connect.side_effect = [TimeoutError, client.connect.return_value]
    result = await discover(hass, "192.0.2.2", HOST)
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"]["host"] == HOST
    assert client.connect.await_count == 2
    client.connect.assert_awaited_with(Endpoint(HOST, PORT), expected_node_id=NODE_ID)


async def test_change_interface(hass, entry, client, setup_speaker, snapshot, updates):
    """Keep a healthy route across announcements and switch on failure."""
    other = "192.0.2.2"
    await setup_speaker(snapshot)
    result = await discover(hass, other, HOST)
    assert result["reason"] == "already_configured"
    assert client.connect.await_count == 2
    client.connect.assert_awaited_with(Endpoint(HOST, PORT), expected_node_id=NODE_ID)
    assert entry.data[CONF_HOST] == HOST

    updates.put_nowait(NodeUnavailable(NODE_ID))
    await hass.async_block_till_done()
    updates.put_nowait(snapshot)
    result = await discover(hass, HOST, other)
    assert result["reason"] == "already_configured"
    await hass.async_block_till_done()
    assert entry.data[CONF_HOST] == other
    client.connect.assert_awaited_with(Endpoint(other, PORT), expected_node_id=NODE_ID)


async def test_address_change_before_timeout(
    hass, entry, client, setup_speaker, snapshot, updates
):
    """A DHCP change can be announced while the previous address is still cached."""
    await setup_speaker(snapshot)
    other = "192.0.2.2"
    node = client.connect.return_value
    client.connect.side_effect = [TimeoutError, node, node]
    updates.put_nowait(snapshot)
    result = await discover(hass, other, HOST)
    assert result["reason"] == "already_configured"
    await hass.async_block_till_done()
    assert entry.data[CONF_HOST] == other
    assert client.watch_speaker.call_count == 2
    client.connect.assert_awaited_with(Endpoint(other, PORT), expected_node_id=NODE_ID)
