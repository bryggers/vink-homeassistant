"""Event platform for what Vink sends to phones."""

from typing import Any

from homeassistant.components.event import EventEntity, EventEntityDescription, EventExtraStoredData
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import EVENT_TYPES, PUBLIC_EVENT_FIELDS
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

    _details: dict[str, Any] | None = None

    async def async_get_last_event_data(self) -> EventExtraStoredData | None:
        """Do not restore private text from earlier configurations."""
        stored = await super().async_get_last_event_data()
        if stored and stored.last_event_attributes:
            stored.last_event_attributes = {
                k: v for k, v in stored.last_event_attributes.items() if k in PUBLIC_EVENT_FIELDS
            }
        return stored

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Drop private details on revocation, even without another notification."""
        return self._details if self.coordinator.record_details else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Do not bring an old message back if access is granted again."""
        if not self.coordinator.record_details:
            self._details = None
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        """Subscribe to the notifications of Vink."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_notification_listener(self._async_handle_notification)
        )

    @callback
    def _async_handle_notification(self, event_type: str, payload: dict[str, Any]) -> None:
        """Record a notification on the entity."""
        self._details = {k: v for k, v in payload.items() if k in ("name", "titel", "text", "link")}
        self._trigger_event(
            event_type, {k: v for k, v in payload.items() if k in PUBLIC_EVENT_FIELDS}
        )
        self.async_write_ha_state()
