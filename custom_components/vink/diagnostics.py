"""Diagnostics support for the Vink integration."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant

from .const import (
    CONF_BATTERY_EXCLUDE,
    CONF_DEVICE_EXCLUDE,
    CONF_HOME_ASSISTANT_URL,
    CONF_NOTIFY_ENTITIES,
    CONF_SENSORS,
)
from .data import VinkConfigEntry

# With the address of the webhook, anybody could make the phones ring
TO_REDACT: frozenset[str] = frozenset(
    {CONF_URL, "link", CONF_API_KEY, CONF_WEBHOOK_ID, CONF_HOME_ASSISTANT_URL, "haushalt_name"}
)

# Phones and sensors are often named after people and rooms
_COUNTED_OPTIONS = (
    CONF_NOTIFY_ENTITIES,
    CONF_SENSORS,
    CONF_BATTERY_EXCLUDE,
    CONF_DEVICE_EXCLUDE,
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: VinkConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics, with numbers instead of names."""
    coordinator = entry.runtime_data.coordinator
    options: dict[str, Any] = dict(entry.options)
    for option in _COUNTED_OPTIONS:
        if option in options:
            options[f"{option}_count"] = len(options.pop(option))
    diagnostics: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "source": entry.source,
            "data": dict(entry.data),
            "options": options,
        },
        "coordinator": {
            "sse_connected": coordinator.sse_connected,
            "consecutive_failures": coordinator.consecutive_failures,
            "last_update_success": coordinator.last_update_success,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval is not None
                else None
            ),
        },
        "reporter": entry.runtime_data.reporter.async_get_statistics(),
    }
    if (data := coordinator.data_or_none) is not None:
        diagnostics["instance"] = {
            "version": data.info.version,
            "instanz_id": data.info.instanz_id,
            "haushalt_name": data.info.haushalt_name,
            "link": data.info.link,
            "bereich": data.info.bereich,
            "funktionen": data.info.funktionen.to_dict(),
        }
        diagnostics["summary"] = {
            "alarms": data.alarms.zahlen.to_dict(),
            "alarms_from_home_assistant_count": sum(alarm.von_dir for alarm in data.alarms.alarme),
            "silences_count": len(data.silences.stumm),
            "maintenance": coordinator.maintenance is not None,
        }
    return async_redact_data(diagnostics, TO_REDACT)
