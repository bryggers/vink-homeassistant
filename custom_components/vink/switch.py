"""Switch platform for the maintenance mode of Vink."""

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_MAINTENANCE_MINUTES, DEFAULT_MAINTENANCE_MINUTES
from .data import VinkConfigEntry
from .entity import VinkEntity
from .errors import translated_errors

PARALLEL_UPDATES = 1

MAINTENANCE_DESCRIPTION = SwitchEntityDescription(
    key="maintenance",
    translation_key="maintenance",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Vink switch entity."""
    async_add_entities(
        [VinkMaintenanceSwitch(entry.runtime_data.coordinator, MAINTENANCE_DESCRIPTION)]
    )


class VinkMaintenanceSwitch(VinkEntity, SwitchEntity):
    """Switch that silences everything but critical alarms for a while."""

    @property
    def available(self) -> bool:
        """The end time stays readable without permission to change it."""
        return super().available and self.coordinator.allows("wartung")

    @property
    def is_on(self) -> bool:
        """Return whether a maintenance is running."""
        return self.coordinator.maintenance is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return when the maintenance ends, and what it is for."""
        if (maintenance := self.coordinator.maintenance) is None:
            return None
        return {
            "until": maintenance.until,
            **({"reason": maintenance.anlass} if self.coordinator.record_details else {}),
            "include_critical": maintenance.auch_kritisches,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start a maintenance that ends on its own."""
        minutes = self.coordinator.config_entry.options.get(
            CONF_MAINTENANCE_MINUTES, DEFAULT_MAINTENANCE_MINUTES
        )
        with translated_errors():
            await self.coordinator.client.async_start_maintenance(minutes)
        await self.coordinator.async_refresh_alarms()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End the maintenance early."""
        with translated_errors():
            await self.coordinator.client.async_end_maintenance()
        await self.coordinator.async_refresh_alarms()
