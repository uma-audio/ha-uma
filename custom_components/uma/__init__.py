"""The Uma integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import UmaConfigEntry, UmaCoordinator
from .media import async_setup_media

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (
    Platform.ASSIST_SATELLITE,
    Platform.BINARY_SENSOR,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SENSOR,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the media endpoint and services once."""
    async_setup_media(hass)
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "request_voice_input",
        entity_domain=Platform.ASSIST_SATELLITE,
        schema=None,
        func="async_request_voice_input",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UmaConfigEntry) -> bool:
    """Start the speaker subscription before creating entities."""
    coordinator = UmaCoordinator(hass, entry)
    await coordinator.async_start()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UmaConfigEntry) -> bool:
    """Unload the speaker's platforms."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
