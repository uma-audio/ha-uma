"""Read-only status of the physical microphone privacy switch."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .features import async_setup_when

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switch status independently of Assist availability."""
    async_setup_when(
        entry,
        async_add_entities,
        UmaMicrophonePrivacy,
        lambda sample: sample.microphone_privacy is not None,
    )


class UmaMicrophonePrivacy(UmaEntity, BinarySensorEntity):
    """On when the microphone privacy switch is engaged."""

    _attr_translation_key = "microphone_privacy"

    def __init__(self, coordinator: UmaCoordinator) -> None:
        super().__init__(coordinator, "microphone_privacy")

    @property
    def available(self) -> bool:
        return super().available and self.is_on is not None

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.microphone_privacy
