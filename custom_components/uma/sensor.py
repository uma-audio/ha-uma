"""Uma measurements and text diagnostics."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import Feature, FeatureKind, Quantity

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .features import async_setup_features

PARALLEL_UPDATES = 0

_DEVICE_CLASSES = {
    Quantity.TEMPERATURE: SensorDeviceClass.TEMPERATURE,
    Quantity.HUMIDITY: SensorDeviceClass.HUMIDITY,
    Quantity.ILLUMINANCE: SensorDeviceClass.ILLUMINANCE,
    Quantity.VOLTAGE: SensorDeviceClass.VOLTAGE,
    Quantity.CURRENT: SensorDeviceClass.CURRENT,
    Quantity.DURATION: SensorDeviceClass.DURATION,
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
        )
        self._apply_feature(feature)

    def _apply_feature(self, feature: Feature) -> None:
        self._feature = feature
        numeric = feature.kind is FeatureKind.NUMBER
        self._attr_device_class = (
            _DEVICE_CLASSES.get(feature.quantity)
            if numeric and feature.quantity is not None
            else None
        )
        self._attr_native_unit_of_measurement = feature.unit or None
        self._attr_suggested_display_precision = feature.decimals if numeric else None
        self._attr_state_class = (
            SensorStateClass.MEASUREMENT if feature.measurement else None
        )
        self._attr_entity_category = (
            EntityCategory.DIAGNOSTIC if feature.diagnostic else None
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        feature = self.coordinator.data.catalog.features.get(self.key)
        if feature is not None and feature != self._feature:
            self._apply_feature(feature)
            # Reapply unit preferences and precision before recording the display unit.
            self.async_registry_entry_updated()
            er.async_get(self.hass).async_update_entity(
                self.entity_id,
                entity_category=self.entity_category,
                unit_of_measurement=self.unit_of_measurement,
            )
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """A missing reading must not retain an old value or become zero."""
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> float | str | None:
        """Return the latest reading."""
        return self.coordinator.data.values.get(self.key)
