"""Discover sensors and controls as the speaker identifies its hardware."""

from collections.abc import Callable

from homeassistant.core import callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from py_uma import Feature, FeatureKind, SpeakerSnapshot

from .coordinator import UmaConfigEntry, UmaCoordinator
from .entity import UmaEntity


@callback
def async_setup_when(
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[UmaCoordinator], UmaEntity],
    supported: Callable[[SpeakerSnapshot], bool],
) -> None:
    """Wait for panel identification before adding a hardware-dependent entity."""
    coordinator = entry.runtime_data
    added = False

    @callback
    def async_discover() -> None:
        nonlocal added
        if not added and supported(coordinator.data):
            added = True
            async_add_entities([factory(coordinator)])

    async_discover()
    if not added:
        entry.async_on_unload(coordinator.async_add_listener(async_discover))


@callback
def async_setup_features(
    entry: UmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[UmaCoordinator, Feature], UmaEntity],
    *kinds: FeatureKind,
) -> None:
    """Add each feature once. An absent key can return in a later catalog."""
    coordinator = entry.runtime_data
    added: set[str] = set()
    revision = None

    @callback
    def async_discover() -> None:
        nonlocal revision
        catalog = coordinator.data.catalog
        if catalog.catalog_revision == revision:
            return
        revision = catalog.catalog_revision
        entities = []
        for key, feature in catalog.features.items():
            if key not in added and feature.kind in kinds:
                entities.append(factory(coordinator, feature))
                added.add(key)
        if entities:
            async_add_entities(entities)

    async_discover()
    entry.async_on_unload(coordinator.async_add_listener(async_discover))
