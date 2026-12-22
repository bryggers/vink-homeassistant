"""Event platform for what Vink sends to phones."""

from typing import Any

from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import EVENT_TYPES
from .data import VinkConfigEntry
from .entity import VinkEntity

PARALLEL_UPDATES = 0

NOTIFICATION_DESCRIPTION = EventEntityDescription(
    key="notification",
    translation_key="notification",
    event_types=list(EVENT_TYPES),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Vink event entity."""
    async_add_entities(
        [VinkNotificationEvent(entry.runtime_data.coordinator, NOTIFICATION_DESCRIPTION)]
    )


class VinkNotificationEvent(VinkEntity, EventEntity):
    """Event entity for everything Vink sends to phones.

    The event type is the severity, so an automation for critical alarms needs no
    template.
    """

    async def async_added_to_hass(self) -> None:
        """Subscribe to the notifications of Vink."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_notification_listener(self._async_handle_notification)
        )

    @callback
    def _async_handle_notification(self, event_type: str, payload: dict[str, Any]) -> None:
        """Record a notification on the entity."""
        self._trigger_event(event_type, payload)
        self.async_write_ha_state()
