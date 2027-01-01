"""Actions (services) for the Vink integration."""

from collections.abc import Callable, Coroutine
from datetime import timedelta
from typing import Any

import probatio as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util, slugify

from .alarms import (
    ReportedAlarm,
    async_entity_path,
    async_make_annotations,
    device_path,
    make_labels,
)
from .const import (
    ALARM_PREFIX,
    ANNOTATION_LINK,
    ATTR_ALARM_ID,
    ATTR_DAYS,
    ATTR_DEVICE_ID,
    ATTR_DURATION,
    ATTR_ENTITY_ID,
    ATTR_ENTRY_ID,
    ATTR_EXPIRES_HOURS,
    ATTR_INCLUDE_CRITICAL,
    ATTR_LINK,
    ATTR_MESSAGE,
    ATTR_NAME,
    ATTR_REASON,
    ATTR_SCOPE,
    ATTR_SEVERITY,
    ATTR_SILENCE_ID,
    ATTR_STATE,
    ATTR_TITLE,
    CONF_MAINTENANCE_MINUTES,
    DEFAULT_DAYS,
    DEFAULT_MAINTENANCE_MINUTES,
    DEFAULT_SILENCE,
    DOMAIN,
    LABEL_ALARM_ID,
    LABEL_DEVICE_ID,
    LABEL_ENTITY_ID,
    MAX_DAYS,
    MAX_EXPIRES_HOURS,
    MAX_MAINTENANCE,
    MAX_SILENCE,
    SCOPES,
    SERVICE_END_MAINTENANCE,
    SERVICE_GET_ALARMS,
    SERVICE_REMOVE_SILENCE,
    SERVICE_REPORT_ALARM,
    SERVICE_RESOLVE_ALARM,
    SERVICE_SILENCE_ALARM,
    SERVICE_START_MAINTENANCE,
    SEVERITIES,
    SEVERITY_WARNING,
    STATES,
)
from .data import VinkConfigEntry, VinkRuntimeData
from .errors import translated_errors
from .helpers import whole_minutes
from .reporter import SOURCE_ACTION
from .sources import camel_case


def _text(value: Any) -> str:
    """Return a text that is not empty."""
    text: str = vol.All(cv.string, vol.Strip, vol.Length(min=1))(value)
    return text


def _duration(longest: timedelta) -> vol.All[Any]:
    """Return a validator for a duration of at least a second."""
    return vol.All(cv.positive_time_period, vol.Range(min=timedelta(seconds=1), max=longest))


_ENTRY = {vol.Optional(ATTR_ENTRY_ID): cv.string}

SCHEMA_REPORT_ALARM = vol.Schema(
    {
        **_ENTRY,
        vol.Required(ATTR_TITLE): _text,
        vol.Required(ATTR_MESSAGE): _text,
        vol.Optional(ATTR_SEVERITY, default=SEVERITY_WARNING): vol.In(SEVERITIES),
        vol.Optional(ATTR_ALARM_ID): _text,
        vol.Optional(ATTR_NAME): _text,
        vol.Optional(ATTR_LINK): cv.url,
        vol.Exclusive(ATTR_DEVICE_ID, "origin"): _text,
        vol.Exclusive(ATTR_ENTITY_ID, "origin"): cv.entity_id,
        vol.Optional(ATTR_EXPIRES_HOURS): vol.All(
            vol.Coerce(float), vol.Range(min=0, min_included=False, max=MAX_EXPIRES_HOURS)
        ),
    }
)
SCHEMA_RESOLVE_ALARM = vol.Schema(
    {
        **_ENTRY,
        vol.Exclusive(ATTR_ALARM_ID, "alarm"): _text,
        vol.Exclusive(ATTR_NAME, "alarm"): _text,
    }
)
SCHEMA_SILENCE_ALARM = vol.Schema(
    {
        **_ENTRY,
        vol.Exclusive(ATTR_ALARM_ID, "alarm"): cv.positive_int,
        vol.Exclusive(ATTR_NAME, "alarm"): _text,
        vol.Optional(ATTR_DURATION, default=DEFAULT_SILENCE): _duration(MAX_SILENCE),
        vol.Optional(ATTR_SCOPE, default="this"): vol.In(SCOPES),
    }
)
SCHEMA_REMOVE_SILENCE = vol.Schema({**_ENTRY, vol.Required(ATTR_SILENCE_ID): _text})
SCHEMA_START_MAINTENANCE = vol.Schema(
    {
        **_ENTRY,
        vol.Optional(ATTR_DURATION): _duration(MAX_MAINTENANCE),
        vol.Optional(ATTR_REASON): cv.string,
        vol.Optional(ATTR_INCLUDE_CRITICAL, default=False): cv.boolean,
    }
)
SCHEMA_END_MAINTENANCE = vol.Schema(_ENTRY)
SCHEMA_GET_ALARMS = vol.Schema(
    {
        **_ENTRY,
        vol.Optional(ATTR_STATE, default="firing"): vol.In(STATES),
        vol.Optional(ATTR_DAYS, default=DEFAULT_DAYS): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_DAYS)
        ),
    }
)


def _invalid(key: str) -> ServiceValidationError:
    """Return a translated error for a call that makes no sense."""
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


def _get_entry(hass: HomeAssistant, entry_id: str | None) -> VinkConfigEntry:
    """Resolve the target Vink instance from an optional config entry ID."""
    if entry_id is not None:
        entry: VinkConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise _invalid("entry_not_found")
        if entry.state is not ConfigEntryState.LOADED:
            raise _invalid("entry_not_loaded")
        return entry

    loaded: list[VinkConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    if not loaded:
        raise _invalid("entry_not_loaded")
    if len(loaded) > 1:
        raise _invalid("entry_id_required")
    return loaded[0]


async def _async_report_alarm(vink: VinkRuntimeData, call: ServiceCall) -> dict[str, Any]:
    """Add an alarm to the list of Home Assistant.

    This never fails because of a device or an entity that does not exist, the
    alarm matters more than the link to it.
    """
    title: str = call.data[ATTR_TITLE]
    device_id: str | None = call.data.get(ATTR_DEVICE_ID)
    entity_id: str | None = call.data.get(ATTR_ENTITY_ID)
    # Vink puts alarms with the same name under one title, so they must not share a
    # name by accident
    name = call.data.get(ATTR_NAME) or f"{ALARM_PREFIX}{camel_case(title)}"
    origin = entity_id or device_id
    alarm_id = call.data.get(ATTR_ALARM_ID) or slugify(f"{name} {origin}" if origin else name)

    identity = {LABEL_ALARM_ID: alarm_id}
    path = None
    if device_id is not None:
        identity[LABEL_DEVICE_ID] = device_id
        path = device_path(device_id)
    elif entity_id is not None:
        identity[LABEL_ENTITY_ID] = entity_id
        path = async_entity_path(call.hass, entity_id)
    annotations = async_make_annotations(call.hass, title, call.data[ATTR_MESSAGE], path)
    if (link := call.data.get(ATTR_LINK)) is not None:
        annotations[ANNOTATION_LINK] = link

    now = dt_util.utcnow()
    before = vink.reporter.async_get(alarm_id)
    expires_hours: float | None = call.data.get(ATTR_EXPIRES_HOURS)
    vink.reporter.async_report(
        ReportedAlarm(
            source=SOURCE_ACTION,
            id=alarm_id,
            labels=make_labels(name, call.data[ATTR_SEVERITY], identity),
            annotations=annotations,
            starts_at=before.starts_at if before is not None else now,
            expires_at=now + timedelta(hours=expires_hours) if expires_hours else None,
        )
    )
    return {"alarm_id": alarm_id, "name": name}


async def _async_resolve_alarm(vink: VinkRuntimeData, call: ServiceCall) -> dict[str, Any]:
    """End alarms. That there are none is no error, automations do not keep track."""
    alarm_id, name = call.data.get(ATTR_ALARM_ID), call.data.get(ATTR_NAME)
    if alarm_id is None and name is None:
        raise _invalid("alarm_missing")
    return {"resolved": vink.reporter.async_resolve(alarm_id=alarm_id, name=name)}


async def _async_silence_alarm(vink: VinkRuntimeData, call: ServiceCall) -> dict[str, Any]:
    alarm_id, name = call.data.get(ATTR_ALARM_ID), call.data.get(ATTR_NAME)
    minutes = whole_minutes(call.data[ATTR_DURATION])
    client = vink.coordinator.client
    if alarm_id is not None:
        result = await client.async_silence_alarm(alarm_id, minutes, SCOPES[call.data[ATTR_SCOPE]])
    elif name is not None:
        result = await client.async_silence_name(name, minutes)
    else:
        raise _invalid("alarm_missing")
    await vink.coordinator.async_refresh_alarms()
    return result.to_dict()


async def _async_remove_silence(vink: VinkRuntimeData, call: ServiceCall) -> dict[str, Any]:
    result = await vink.coordinator.client.async_remove_silence(call.data[ATTR_SILENCE_ID])
    await vink.coordinator.async_refresh_alarms()
    return result


async def _async_start_maintenance(vink: VinkRuntimeData, call: ServiceCall) -> dict[str, Any]:
    duration: timedelta | None = call.data.get(ATTR_DURATION)
    until = await vink.coordinator.client.async_start_maintenance(
        whole_minutes(duration)
        if duration is not None
        else vink.coordinator.config_entry.options.get(
            CONF_MAINTENANCE_MINUTES, DEFAULT_MAINTENANCE_MINUTES
        ),
        reason=call.data.get(ATTR_REASON),
        include_critical=call.data[ATTR_INCLUDE_CRITICAL],
    )
    await vink.coordinator.async_refresh_alarms()
    return {"bis": until}


async def _async_end_maintenance(vink: VinkRuntimeData, _: ServiceCall) -> dict[str, Any]:
    ended = await vink.coordinator.client.async_end_maintenance()
    await vink.coordinator.async_refresh_alarms()
    return {"beendet": ended}


async def _async_get_alarms(vink: VinkRuntimeData, call: ServiceCall) -> dict[str, Any]:
    """Return alarms and silences, which contain the IDs the other actions need."""
    client = vink.coordinator.client
    state: str = call.data[ATTR_STATE]
    alarms = await client.async_get_alarms(
        STATES[state], call.data[ATTR_DAYS] if state == "all" else None
    )
    return {**alarms.to_dict(), **(await client.async_get_silences()).to_dict()}


type _Handler = Callable[[VinkRuntimeData, ServiceCall], Coroutine[Any, Any, dict[str, Any]]]

_ACTIONS: dict[str, tuple[_Handler, vol.Schema, SupportsResponse]] = {
    SERVICE_REPORT_ALARM: (_async_report_alarm, SCHEMA_REPORT_ALARM, SupportsResponse.OPTIONAL),
    SERVICE_RESOLVE_ALARM: (
        _async_resolve_alarm,
        SCHEMA_RESOLVE_ALARM,
        SupportsResponse.OPTIONAL,
    ),
    SERVICE_SILENCE_ALARM: (
        _async_silence_alarm,
        SCHEMA_SILENCE_ALARM,
        SupportsResponse.OPTIONAL,
    ),
    SERVICE_REMOVE_SILENCE: (
        _async_remove_silence,
        SCHEMA_REMOVE_SILENCE,
        SupportsResponse.OPTIONAL,
    ),
    SERVICE_START_MAINTENANCE: (
        _async_start_maintenance,
        SCHEMA_START_MAINTENANCE,
        SupportsResponse.OPTIONAL,
    ),
    SERVICE_END_MAINTENANCE: (
        _async_end_maintenance,
        SCHEMA_END_MAINTENANCE,
        SupportsResponse.OPTIONAL,
    ),
    SERVICE_GET_ALARMS: (_async_get_alarms, SCHEMA_GET_ALARMS, SupportsResponse.ONLY),
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register all Vink domain actions."""

    def _register(
        name: str, handler: _Handler, schema: vol.Schema, supports_response: SupportsResponse
    ) -> None:
        async def _handle(call: ServiceCall) -> ServiceResponse:
            entry = _get_entry(hass, call.data.get(ATTR_ENTRY_ID))
            permission = {
                SERVICE_REPORT_ALARM: "melden",
                SERVICE_RESOLVE_ALARM: "melden",
                SERVICE_START_MAINTENANCE: "wartung",
                SERVICE_END_MAINTENANCE: "wartung",
                SERVICE_SILENCE_ALARM: "stumm",
                SERVICE_REMOVE_SILENCE: "stumm",
            }.get(name)
            if name == SERVICE_GET_ALARMS and call.data[ATTR_STATE] == "all":
                permission = "verlauf"
            coordinator = entry.runtime_data.coordinator
            if (permission and not coordinator.allows(permission)) or (
                call.data.get(ATTR_INCLUDE_CRITICAL) and not coordinator.allows("kritisch")
            ):
                raise _invalid("insufficient_scope")
            with translated_errors():
                return await handler(entry.runtime_data, call)

        hass.services.async_register(
            DOMAIN, name, _handle, schema=schema, supports_response=supports_response
        )

    for name, (handler, schema, supports_response) in _ACTIONS.items():
        _register(name, handler, schema, supports_response)
