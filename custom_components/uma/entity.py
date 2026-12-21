"""Common identity and command handling for Uma entities."""

from collections.abc import Awaitable

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from py_uma import SpeakerResult, UmaError

from .coordinator import UmaCoordinator


class UmaEntity(CoordinatorEntity[UmaCoordinator]):
    """An entity identified by the speaker and a stable key."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UmaCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self.key = key
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.node_id:016x}_{key}"

    async def async_update(self) -> None:
        """The subscription supplies fresh data without polling."""

    async def async_command(self, command: Awaitable[SpeakerResult]) -> None:
        """Send a command once and leave applied state to the subscription."""
        try:
            await command
        except ValueError as exc:
            raise ServiceValidationError(str(exc)) from exc
        except (UmaError, OSError) as exc:
            raise HomeAssistantError(str(exc)) from exc
