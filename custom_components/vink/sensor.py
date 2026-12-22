"""Sensor platform for the Vink integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import MAX_LISTED_ALARMS
from .coordinator import VinkCoordinator
from .data import VinkConfigEntry
from .entity import VinkEntity
from .models import VinkCounts

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VinkSensorEntityDescription(SensorEntityDescription):
    """Describe a Vink sensor entity."""

    value_fn: Callable[[VinkCounts], int]
    attrs_fn: Callable[[VinkCoordinator], dict[str, Any]] | None = None


def _alarms(coordinator: VinkCoordinator) -> dict[str, Any]:
    """Return the worst alarms, for dashboards and notifications."""
    base_url = coordinator.client.base_url
    return {
        "alarms": [
            {
                "title": alarm.titel,
                "text": alarm.text,
                "severity": alarm.schwere,
                "since": alarm.beginn,
                "link": alarm.link or (f"{base_url}{alarm.pfad}" if alarm.pfad else None),
            }
            for alarm in coordinator.data.alarms.laute[:MAX_LISTED_ALARMS]
        ]
    }


SENSOR_DESCRIPTIONS: tuple[VinkSensorEntityDescription, ...] = (
    VinkSensorEntityDescription(
        key="active_alarms",
        translation_key="active_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda counts: counts.laut,
        attrs_fn=_alarms,
    ),
    VinkSensorEntityDescription(
        key="critical_alarms",
        translation_key="critical_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda counts: counts.kritisch,
    ),
    VinkSensorEntityDescription(
        key="silenced_alarms",
        translation_key="silenced_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda counts: counts.stumm,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Vink sensor entities."""
    async_add_entities(
        VinkSensorEntity(entry.runtime_data.coordinator, description)
        for description in SENSOR_DESCRIPTIONS
    )


class VinkSensorEntity(VinkEntity, SensorEntity):
    """Sensor entity representing a number of alarms."""

    entity_description: VinkSensorEntityDescription

    # Vink has a history of its own
    _unrecorded_attributes = frozenset({"alarms"})

    @property
    def native_value(self) -> int:
        """Return the number of alarms."""
        return self.entity_description.value_fn(self.coordinator.data.alarms.zahlen)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the alarms behind the number."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
