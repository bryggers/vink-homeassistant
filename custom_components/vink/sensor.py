"""Sensor platform for the Vink integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import MAX_LISTED_ALARMS
from .coordinator import VinkCoordinator
from .data import VinkConfigEntry
from .entity import VinkEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VinkSensorEntityDescription(SensorEntityDescription):
    """Describe a Vink sensor entity."""

    value_fn: Callable[[VinkCoordinator], int | datetime | None]
    needs_confirmation: bool = True
    local: bool = False
    attrs_fn: Callable[[VinkCoordinator], dict[str, Any]] | None = None


def _alarms(coordinator: VinkCoordinator) -> dict[str, Any]:
    """Return the worst alarms, for dashboards and notifications."""
    if not coordinator.allows("details"):
        return {}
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
        value_fn=lambda coord: coord.data.alarms.zahlen.laut,
        attrs_fn=_alarms,
    ),
    VinkSensorEntityDescription(
        key="critical_alarms",
        translation_key="critical_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coord: coord.data.alarms.zahlen.kritisch,
    ),
    VinkSensorEntityDescription(
        key="silenced_alarms",
        translation_key="silenced_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coord: coord.data.alarms.zahlen.stumm,
    ),
    VinkSensorEntityDescription(
        key="open_alarms",
        translation_key="open_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coord: coord.data.alarms.zahlen.alle,
    ),
    VinkSensorEntityDescription(
        key="warnings",
        translation_key="warnings",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coord: coord.data.alarms.zahlen.warnung,
    ),
    VinkSensorEntityDescription(
        key="information",
        translation_key="information",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coord: coord.data.alarms.zahlen.info,
    ),
    VinkSensorEntityDescription(
        key="silenced_critical_alarms",
        translation_key="silenced_critical_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coord: coord.data.alarms.silenced_critical,
    ),
    VinkSensorEntityDescription(
        key="oldest_open_alarm",
        translation_key="oldest_open_alarm",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda coord: coord.data.alarms.oldest,
    ),
    VinkSensorEntityDescription(
        key="maintenance_until",
        translation_key="maintenance_until",
        device_class=SensorDeviceClass.TIMESTAMP,
        needs_confirmation=False,
        value_fn=lambda coord: running.until if (running := coord.maintenance) else None,
    ),
    VinkSensorEntityDescription(
        key="next_silence_end",
        translation_key="next_silence_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        needs_confirmation=False,
        value_fn=lambda coord: coord.next_silence_end,
    ),
    VinkSensorEntityDescription(
        key="last_confirmed_status",
        translation_key="last_confirmed_status",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_confirmation=False,
        local=True,
        value_fn=lambda coord: (
            data.alarms.zahlen.confirmed_at if (data := coord.data_or_none) else None
        ),
    ),
    VinkSensorEntityDescription(
        key="pending_reports",
        translation_key="pending_reports",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_confirmation=False,
        local=True,
        value_fn=lambda coord: coord.config_entry.runtime_data.reporter.pending_count,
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
    """Expose an alarm count, timestamp or local delivery status."""

    entity_description: VinkSensorEntityDescription

    # Vink has a history of its own
    _unrecorded_attributes = frozenset({"alarms"})

    @property
    def available(self) -> bool:
        """Outgoing reports are observable even when Vink cannot be reached."""
        if self.entity_description.local:
            return True
        if self.entity_description.needs_confirmation:
            return self.coordinator.confirmed
        return super().available

    @property
    def native_value(self) -> int | datetime | None:
        """Return the current number or timestamp."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the alarms behind the number."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
