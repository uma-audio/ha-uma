"""Uma measurements and text diagnostics."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import Feature, FeatureKind

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .features import async_setup_features

PARALLEL_UPDATES = 0

_DEVICE_CLASSES = {
    "esp32_temperature": SensorDeviceClass.TEMPERATURE,
    "stm32_temperature": SensorDeviceClass.TEMPERATURE,
    "pcb_temperature": SensorDeviceClass.TEMPERATURE,
    "amp_temperature": SensorDeviceClass.TEMPERATURE,
    "panel_temperature": SensorDeviceClass.TEMPERATURE,
    "panel_humidity": SensorDeviceClass.HUMIDITY,
    "panel_illuminance": SensorDeviceClass.ILLUMINANCE,
    "usb_c_voltage": SensorDeviceClass.VOLTAGE,
    "amp_voltage": SensorDeviceClass.VOLTAGE,
    "supply_voltage": SensorDeviceClass.VOLTAGE,
    "usb_pd_current_limit": SensorDeviceClass.CURRENT,
    "uptime": SensorDeviceClass.DURATION,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up advertised readings."""
    async_setup_features(
        entry, async_add_entities, UmaSensor, FeatureKind.NUMBER, FeatureKind.TEXT
    )


class UmaSensor(UmaEntity, SensorEntity):
    """One reading from the speaker's hardware catalog."""

    def __init__(self, coordinator: UmaCoordinator, feature: Feature) -> None:
        super().__init__(coordinator, feature.key)
        self.entity_description = SensorEntityDescription(
            key=feature.key,
            translation_key=feature.key,
            name=feature.key.replace("_", " ").capitalize(),
            entity_category=EntityCategory.DIAGNOSTIC if feature.diagnostic else None,
            device_class=_DEVICE_CLASSES.get(feature.key),
            native_unit_of_measurement=feature.unit or None,
            suggested_display_precision=(
                feature.decimals if feature.kind is FeatureKind.NUMBER else None
            ),
            state_class=SensorStateClass.MEASUREMENT if feature.measurement else None,
        )

    @property
    def available(self) -> bool:
        """A missing reading must not retain an old value or become zero."""
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> float | str | None:
        """Return the latest reading."""
        return self.coordinator.data.values.get(self.key)
