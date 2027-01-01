"""Binary sensor platform for the Vink integration."""

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import VinkCoordinator
from .data import VinkConfigEntry
from .entity import VinkEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VinkBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe a Vink binary sensor entity."""

    is_on_fn: Callable[[VinkCoordinator], bool | None]
    needs_confirmation: bool = False
    local: bool = False


BINARY_SENSOR_DESCRIPTIONS: tuple[VinkBinarySensorEntityDescription, ...] = (
    VinkBinarySensorEntityDescription(
        key="alarm",
        translation_key="alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        needs_confirmation=True,
        is_on_fn=lambda coordinator: coordinator.data.alarms.zahlen.alle > 0,
    ),
    VinkBinarySensorEntityDescription(
        key="critical_alarm",
        translation_key="critical_alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        needs_confirmation=True,
        is_on_fn=lambda coord: (
            coord.data.alarms.zahlen.kritisch + coord.data.alarms.silenced_critical > 0
        ),
    ),
    VinkBinarySensorEntityDescription(
        key="critical_alarm_silenced",
        translation_key="critical_alarm_silenced",
        device_class=BinarySensorDeviceClass.PROBLEM,
        needs_confirmation=True,
        is_on_fn=lambda coord: coord.data.alarms.silenced_critical > 0,
    ),
    VinkBinarySensorEntityDescription(
        key="maintenance_includes_critical",
        translation_key="maintenance_includes_critical",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda coord: bool((m := coord.maintenance) and m.auch_kritisches),
    ),
    VinkBinarySensorEntityDescription(
        key="alarm_status_confirmed",
        translation_key="alarm_status_confirmed",
        entity_category=EntityCategory.DIAGNOSTIC,
        local=True,
        is_on_fn=lambda coord: coord.confirmed,
    ),
    VinkBinarySensorEntityDescription(
        key="last_report_success",
        translation_key="last_report_success",
        entity_category=EntityCategory.DIAGNOSTIC,
        local=True,
        is_on_fn=lambda coord: coord.config_entry.runtime_data.reporter.last_report_success,
    ),
    VinkBinarySensorEntityDescription(
        key="fallback_configured",
        translation_key="fallback_configured",
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda coord: coord.data.info.funktionen.ersatzweg,
    ),
    VinkBinarySensorEntityDescription(
        key="sse_connected",
        translation_key="sse_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        local=True,
        is_on_fn=lambda coordinator: coordinator.sse_connected,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Vink binary sensor entities."""
    async_add_entities(
        VinkBinarySensorEntity(entry.runtime_data.coordinator, description)
        for description in BINARY_SENSOR_DESCRIPTIONS
    )


class VinkBinarySensorEntity(VinkEntity, BinarySensorEntity):
    """Binary sensor entity for Vink."""

    entity_description: VinkBinarySensorEntityDescription

    @property
    def available(self) -> bool:
        """An unconfirmed source must never give an all-clear."""
        if self.entity_description.local:
            return True
        if self.entity_description.needs_confirmation:
            return self.coordinator.confirmed
        return super().available

    @property
    def is_on(self) -> bool | None:
        """Return whether the binary sensor is active."""
        return self.entity_description.is_on_fn(self.coordinator)
