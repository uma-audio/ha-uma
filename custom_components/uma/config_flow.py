"""Set up an Uma speaker by address or Zeroconf."""

import re
from typing import Any

import probatio
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST, CONF_PORT
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from py_uma import AckStatus, CommandRejected, Endpoint, UmaClient, UmaError

from .const import DEFAULT_PORT, DOMAIN

_USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
    }
)


def _control_endpoint(properties: dict[str, Any]) -> tuple[int, int] | None:
    """Read the sender ID and control port from a compatible TXT record."""
    # DNS-SD keys are case-insensitive, but Zeroconf preserves their spelling.
    for key, value in properties.items():
        name = key.lower()
        if name in ("v", "cv") and value != properties.get(name):
            return None

    identity = properties.get("id")
    control = properties.get("ctl")
    if (
        properties.get("v") != "4"
        or properties.get("cv") != "1"
        or not isinstance(identity, str)
        or not re.fullmatch(r"[a-fA-F0-9]{16}", identity)
        or not isinstance(control, str)
        or not re.fullmatch(r"[0-9]{1,5}", control)
    ):
        return None
    node_id, port = int(identity, 16), int(control)
    if not node_id or not 1 <= port <= 65535:
        return None
    return node_id, port


class UmaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Connect to a speaker and verify native control support."""

    _title: str
    _data: dict[str, Any]

    async def _async_probe(
        self, host: str, port: int, expected_id: int | None = None
    ) -> str | None:
        """Verify the speaker before creating an entry or updating its address."""
        try:
            endpoint = Endpoint(host, port)
            async with UmaClient(discover=False) as client:
                node = await client.connect(endpoint, expected_node_id=expected_id)
                info = await client.speaker_info(node.node_id)
        except CommandRejected as exc:
            if exc.status in (AckStatus.BAD_REQUEST, AckStatus.NOT_SUPPORTED):
                return "unsupported"
            return "cannot_connect"
        except ValueError, OSError, UmaError:
            return "cannot_connect"

        if expected_id is None:
            await self.async_set_unique_id(
                f"{node.node_id:016x}", raise_on_progress=False
            )
        address = {CONF_HOST: host, CONF_PORT: port}
        self._abort_if_unique_id_configured(updates=address)
        self._title = node.name or info.model
        self._data = {**address, CONF_CLIENT_ID: f"{client.installation_id:016x}"}
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual setup."""
        errors = {}
        if user_input is not None:
            error = await self._async_probe(
                user_input[CONF_HOST].strip(), user_input[CONF_PORT]
            )
            if error is None:
                return self.async_create_entry(title=self._title, data=self._data)
            errors["base"] = error

        return self.async_show_form(
            step_id="user", data_schema=_USER_SCHEMA, errors=errors
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Find a working IPv4 address for an advertised speaker."""
        control = _control_endpoint(discovery_info.properties)
        hosts = [
            str(ip)
            for ip in discovery_info.ip_addresses
            if ip.version == 4 and not ip.is_unspecified and not ip.is_link_local
        ]
        if not hosts or control is None:
            return self.async_abort(reason="invalid_discovery")

        node_id, port = control
        entry = await self.async_set_unique_id(f"{node_id:016x}")
        if entry and entry.source == SOURCE_IGNORE:
            self._abort_if_unique_id_configured()
        if entry and entry.data[CONF_PORT] == port and entry.data[CONF_HOST] in hosts:
            if len(hosts) == 1:
                self._abort_if_unique_id_configured()
            # A DHCP change can leave the old address cached before the feed times out.
            current = entry.data[CONF_HOST]
            hosts.remove(current)
            failed = entry.state in (
                ConfigEntryState.SETUP_RETRY,
                ConfigEntryState.SETUP_ERROR,
            ) or (
                entry.state is ConfigEntryState.LOADED
                and not entry.runtime_data.last_update_success
            )
            if not failed:
                hosts.insert(0, current)

        for host in hosts:
            error = await self._async_probe(host, port, node_id)
            if error is None:
                self.context["title_placeholders"] = {"name": self._title}
                return await self.async_step_discovery_confirm()
        return self.async_abort(reason=error)

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for confirmation before adding a discovered speaker."""
        if user_input is not None:
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=self._title, data=self._data)

        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "name": self._title,
                "host": self._data[CONF_HOST],
            },
        )
