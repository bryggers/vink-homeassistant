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

    is_on_fn: Callable[[VinkCoordinator], bool]


BINARY_SENSOR_DESCRIPTIONS: tuple[VinkBinarySensorEntityDescription, ...] = (
    VinkBinarySensorEntityDescription(
        key="alarm",
        translation_key="alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda coordinator: coordinator.data.alarms.zahlen.laut > 0,
    ),
    VinkBinarySensorEntityDescription(
        key="critical_alarm",
        translation_key="critical_alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda coordinator: coordinator.data.alarms.zahlen.kritisch > 0,
    ),
    VinkBinarySensorEntityDescription(
        key="sse_connected",
        translation_key="sse_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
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
    def is_on(self) -> bool:
        """Return whether the binary sensor is active."""
        return self.entity_description.is_on_fn(self.coordinator)
