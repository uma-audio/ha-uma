"""Uma panel controls."""

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import Feature, FeatureKind

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity
from .features import async_setup_features

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up advertised selectors."""
    async_setup_features(entry, async_add_entities, UmaSelect, FeatureKind.SELECT)


class UmaSelect(UmaEntity, SelectEntity):
    """A control whose applied setting is reported by the speaker."""

    def __init__(self, coordinator: UmaCoordinator, feature: Feature) -> None:
        super().__init__(coordinator, feature.key)
        self.entity_description = SelectEntityDescription(
            key=feature.key,
            translation_key=feature.key,
            name=feature.key.replace("_", " ").capitalize(),
        )

    @property
    def available(self) -> bool:
        """Keep the control writable even when its applied setting is unknown."""
        return super().available and bool(self.options)

    @property
    def options(self) -> list[str]:
        """Return the current catalog's choice tokens in hardware order."""
        feature = self.coordinator.data.catalog.features.get(self.key)
        return list(feature.choices) if feature else []

    @property
    def current_option(self) -> str | None:
        """Only report settings confirmed by the speaker."""
        value = self.coordinator.data.values.get(self.key)
        return value if isinstance(value, str) else None

    async def async_select_option(self, option: str) -> None:
        """Queue a setting against the current catalog revision."""
        coordinator = self.coordinator
        await self.async_command(
            coordinator.client.set_feature(
                coordinator.node_id, self.key, option, catalog=coordinator.data.catalog
            )
        )
