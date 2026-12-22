"""What Home Assistant notices on its own: sensors, batteries, devices, repairs.

A source returns all of its alarms every time it is asked. It gets the ones from
the last time, because a state that says nothing must not end an alarm.
"""

from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from math import isfinite
from typing import ClassVar

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    EventStateChangedData,
    HassJob,
    HomeAssistant,
    State,
    async_noop,
    callback,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util, slugify

from .alarms import (
    PATH_REPAIRS,
    ReportedAlarm,
    async_device_name,
    async_entity_name,
    async_entity_path,
    async_make_annotations,
    device_path,
    integration_path,
    make_labels,
)
from .const import (
    ALARM_BATTERY_LOW,
    ALARM_DEVICE_OFFLINE,
    ALARM_INTEGRATION_FAILED,
    ALARM_PREFIX,
    ALARM_REPAIR,
    ALARM_SENSOR,
    BATTERY_HYSTERESIS,
    CONF_BATTERIES,
    CONF_BATTERY_EXCLUDE,
    CONF_BATTERY_THRESHOLD,
    CONF_DEVICE_EXCLUDE,
    CONF_DEVICE_MINUTES,
    CONF_DEVICES,
    CONF_REPAIRS,
    CONF_SENSOR_DELAY,
    CONF_SENSORS,
    DEFAULT_BATTERY_THRESHOLD,
    DEFAULT_DEVICE_MINUTES,
    DEFAULT_SENSOR_DELAY,
    DOMAIN,
    LABEL_CONFIG_ENTRY_ID,
    LABEL_DEVICE_ID,
    LABEL_ENTITY_ID,
    LABEL_ISSUE_ID,
    MOBILE_APP_DOMAIN,
    REPAIR_GRACE,
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_WARNING,
)
from .data import VinkConfigEntry
from .startup import async_not_before_start, async_time_since_start
from .texts import get_texts

# The state says nothing about what the entity stands for
_SILENT_STATES = (STATE_UNAVAILABLE, STATE_UNKNOWN)

# Phones run low and leave the network all the time, and Vink is not told about itself
_IGNORED_DOMAINS = frozenset({MOBILE_APP_DOMAIN, DOMAIN})

_FAILED_STATES = frozenset(
    {
        ConfigEntryState.SETUP_ERROR,
        ConfigEntryState.SETUP_RETRY,
        ConfigEntryState.MIGRATION_ERROR,
    }
)

_CRITICAL_DEVICE_CLASSES = frozenset(
    {
        BinarySensorDeviceClass.SMOKE,
        BinarySensorDeviceClass.GAS,
        BinarySensorDeviceClass.CO,
        BinarySensorDeviceClass.MOISTURE,
        BinarySensorDeviceClass.SAFETY,
    }
)

_ISSUE_SEVERITIES: dict[str | None, str] = {
    ir.IssueSeverity.CRITICAL: SEVERITY_CRITICAL,
    ir.IssueSeverity.ERROR: SEVERITY_WARNING,
    ir.IssueSeverity.WARNING: SEVERITY_INFO,
}


def camel_case(text: str) -> str:
    """Return a text as one word in the style of alarm names, like 'WaterInCellar'."""
    return "".join(word.capitalize() for word in slugify(text).split("_"))


async def _async_integration_names(hass: HomeAssistant, domains: set[str]) -> dict[str, str]:
    """Return the names of integrations by their domain."""
    titles = await async_get_translations(hass, hass.config.language, "title", domains)
    return {domain: titles.get(f"component.{domain}.title", domain) for domain in domains}


def _with_integration(integration: str, text: str) -> str:
    """Return a text that names the integration."""
    return text if integration.casefold() in text.casefold() else f"{integration}: {text}"


@callback
def _async_watched_device(
    hass: HomeAssistant, device_id: str, exclude: frozenset[str]
) -> dr.AnyDeviceEntry | None:
    """Return a device, unless it is not supposed to raise any alarm."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None or device.disabled or device_id in exclude:
        return None
    entry = hass.config_entries.async_get_entry(device.config_entry_id)
    return device if entry is not None and entry.domain not in _IGNORED_DOMAINS else None


class AlarmSource(ABC):
    """Find all alarms of one kind."""

    key: ClassVar[str]

    def __init__(self, hass: HomeAssistant, entry: VinkConfigEntry) -> None:
        """Keep the entry, whose options may change when an entity gets another ID."""
        self._hass = hass
        self._entry = entry

    @callback
    def async_follow(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call back on changes that cannot wait for the regular check, until told to stop."""
        return async_noop

    async def async_prepare(self) -> None:  # noqa: B027
        """Load what it takes to describe the alarms, most sources need nothing."""

    @abstractmethod
    @callback
    def async_find(self, known: Mapping[str, ReportedAlarm]) -> Iterable[ReportedAlarm]:
        """Return the alarms that are firing, given those from the last time."""


class SensorSource(AlarmSource):
    """Binary sensors the user has chosen, each is an alarm while it is on."""

    key = "sensor"

    def __init__(self, hass: HomeAssistant, entry: VinkConfigEntry) -> None:
        """Remember how long a sensor has to be on."""
        super().__init__(hass, entry)
        self._delay = timedelta(seconds=entry.options.get(CONF_SENSOR_DELAY, DEFAULT_SENSOR_DELAY))
        self._update: CALLBACK_TYPE = async_noop
        self._cancel_timer: CALLBACK_TYPE = async_noop

    @property
    def _entity_ids(self) -> list[str]:
        """Return the sensors to watch."""
        entity_ids: list[str] = self._entry.options[CONF_SENSORS]
        return entity_ids

    @callback
    def async_follow(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Follow the sensors."""
        self._update = update

        @callback
        def _changed(_event: Event[EventStateChangedData]) -> None:
            update()

        unsubscribe = async_track_state_change_event(self._hass, self._entity_ids, _changed)

        @callback
        def _stop() -> None:
            unsubscribe()
            self._cancel_timer()

        return _stop

    @callback
    def _async_wait_until(self, point_in_time: datetime | None) -> None:
        """Look again when the next sensor has been on for long enough."""

        @callback
        def _due(_now: datetime) -> None:
            self._cancel_timer = async_noop
            self._update()

        self._cancel_timer()
        self._cancel_timer = (
            async_track_point_in_utc_time(
                self._hass, HassJob(_due, cancel_on_shutdown=True), point_in_time
            )
            if point_in_time is not None
            else async_noop
        )

    @callback
    def async_find(self, known: Mapping[str, ReportedAlarm]) -> Iterable[ReportedAlarm]:
        """Return an alarm for every sensor that is on."""
        now = dt_util.utcnow()
        registry = er.async_get(self._hass)
        alarms = []
        pending = []
        for entity_id in self._entity_ids:
            entry = registry.async_get(entity_id)
            if entry is not None and entry.platform == DOMAIN:
                # An alarm about alarms in Vink would keep itself alive
                continue
            state = self._hass.states.get(entity_id)
            before = known.get(entity_id)
            if state is None or state.state in _SILENT_STATES:
                if before is not None:
                    alarms.append(before)
            elif state.state == STATE_ON:
                due = state.last_changed + self._delay
                if before is None and due > now:
                    pending.append(due)
                else:
                    alarms.append(self._async_alarm(state, before))
        self._async_wait_until(min(pending, default=None))
        return alarms

    @callback
    def _async_alarm(self, state: State, before: ReportedAlarm | None) -> ReportedAlarm:
        """Return the alarm of a sensor, by what its device class stands for."""
        texts = get_texts(self._hass)
        device_class = state.attributes.get(ATTR_DEVICE_CLASS)
        if device_class in texts.sensors:
            name, summary = f"{ALARM_PREFIX}{camel_case(device_class)}", texts.sensors[device_class]
        else:
            name, summary = ALARM_SENSOR, texts.sensor
        is_critical = device_class in _CRITICAL_DEVICE_CLASSES
        return ReportedAlarm(
            source=self.key,
            id=state.entity_id,
            labels=make_labels(
                name,
                SEVERITY_CRITICAL if is_critical else SEVERITY_WARNING,
                {LABEL_ENTITY_ID: state.entity_id},
            ),
            annotations=async_make_annotations(
                self._hass,
                summary,
                async_entity_name(self._hass, state),
                async_entity_path(self._hass, state.entity_id),
            ),
            starts_at=before.starts_at if before is not None else state.last_changed,
        )


class BatterySource(AlarmSource):
    """Low batteries, one alarm per device."""

    key = "battery"

    def __init__(self, hass: HomeAssistant, entry: VinkConfigEntry) -> None:
        """Remember when a battery counts as low."""
        super().__init__(hass, entry)
        self._threshold: int = entry.options.get(CONF_BATTERY_THRESHOLD, DEFAULT_BATTERY_THRESHOLD)
        self._exclude = frozenset(entry.options.get(CONF_BATTERY_EXCLUDE, []))

    @callback
    def async_find(self, known: Mapping[str, ReportedAlarm]) -> Iterable[ReportedAlarm]:
        """Return an alarm for every device with a low battery."""
        low: defaultdict[str, dict[str, float | None]] = defaultdict(dict)
        for entity in er.async_get(self._hass).entities.values():
            if (
                entity.device_id is None
                or entity.disabled
                or entity.domain not in (SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN)
                or (entity.device_class or entity.original_device_class)
                != SensorDeviceClass.BATTERY
            ):
                continue
            before = known.get(entity.device_id)
            was_low = before is not None and entity.entity_id in before.entity_ids
            state = self._hass.states.get(entity.entity_id)
            level = _battery_level(state)
            if self._is_low(state, level, was_low=was_low):
                low[entity.device_id][entity.entity_id] = level

        return [
            self._async_alarm(device, levels, known.get(device_id))
            for device_id, levels in low.items()
            if (device := _async_watched_device(self._hass, device_id, self._exclude))
        ]

    def _is_low(self, state: State | None, level: float | None, *, was_low: bool) -> bool:
        """Return whether a battery is low, which it stays until it is clearly better."""
        if state is None or state.state in _SILENT_STATES:
            return was_low
        if state.domain == BINARY_SENSOR_DOMAIN:
            return state.state == STATE_ON
        if level is None:
            return was_low
        return level < self._threshold + (BATTERY_HYSTERESIS if was_low else 0)

    @callback
    def _async_alarm(
        self,
        device: dr.AnyDeviceEntry,
        levels: Mapping[str, float | None],
        before: ReportedAlarm | None,
    ) -> ReportedAlarm:
        """Return the alarm of a device, with the level of its lowest battery."""
        texts = get_texts(self._hass)
        description = async_device_name(self._hass, device)
        if numbers := [level for level in levels.values() if level is not None]:
            description = texts.battery_level.format(name=description, level=round(min(numbers)))
        elif before is not None:
            # The last known level says more than none
            description = before.description
        return ReportedAlarm(
            source=self.key,
            id=device.id,
            labels=make_labels(ALARM_BATTERY_LOW, SEVERITY_WARNING, {LABEL_DEVICE_ID: device.id}),
            annotations=async_make_annotations(
                self._hass, texts.battery_low, description, device_path(device.id)
            ),
            starts_at=before.starts_at if before is not None else dt_util.utcnow(),
            entity_ids=tuple(sorted(levels)),
        )


def _battery_level(state: State | None) -> float | None:
    """Return the level of a battery sensor, or None if the state is no number."""
    if state is None or state.domain != SENSOR_DOMAIN:
        return None
    try:
        level = float(state.state)
    except ValueError:
        return None
    return level if isfinite(level) else None


class DeviceSource(AlarmSource):
    """Devices that have been unavailable for a while.

    If a whole integration has failed, there is one alarm for it instead of one for
    each of its devices.
    """

    key = "device"

    def __init__(self, hass: HomeAssistant, entry: VinkConfigEntry) -> None:
        """Remember how long a device may be away."""
        super().__init__(hass, entry)
        self._patience = timedelta(
            minutes=entry.options.get(CONF_DEVICE_MINUTES, DEFAULT_DEVICE_MINUTES)
        )
        self._exclude = frozenset(entry.options.get(CONF_DEVICE_EXCLUDE, []))
        # Config entries that do not work, and when the others began to work again
        self._failed_since: dict[str, datetime] = {}
        self._loaded_at: dict[str, datetime] = {}
        self._names: dict[str, str] = {}

    async def async_prepare(self) -> None:
        """Load the names of integrations that have failed."""
        entries = self._hass.config_entries.async_entries()
        self._names = await _async_integration_names(
            self._hass, {entry.domain for entry in entries if entry.state in _FAILED_STATES}
        )

    @callback
    def async_find(self, known: Mapping[str, ReportedAlarm]) -> Iterable[ReportedAlarm]:
        """Return an alarm for every failed integration, and every device that is away."""
        now = dt_util.utcnow()
        self._async_follow_entries(known, now)
        entities: defaultdict[str, list[er.RegistryEntry]] = defaultdict(list)
        for entity in er.async_get(self._hass).entities.values():
            if entity.device_id is not None and not entity.disabled:
                entities[entity.device_id].append(entity)

        alarms = []
        failed = set()
        for device_id, of_device in entities.items():
            device = _async_watched_device(self._hass, device_id, self._exclude)
            if device is None:
                continue
            alarm = before = known.get(device_id)
            entry = self._hass.config_entries.async_get_known_entry(device.config_entry_id)
            if entry.state is ConfigEntryState.LOADED:
                alarm = self._async_check_device(device, of_device, before, now)
            elif entry.entry_id in self._failed_since:
                failed.add(entry.entry_id)
            if alarm is not None:
                alarms.append(alarm)

        for entry_id in failed:
            before = known.get(entry_id)
            if before is not None or now - self._failed_since[entry_id] >= self._patience:
                alarms.append(self._async_integration_alarm(entry_id, before))
        return alarms

    @callback
    def _async_follow_entries(self, known: Mapping[str, ReportedAlarm], now: datetime) -> None:
        """Keep track of which integrations do not work, and since when."""
        failed = {}
        for entry in self._hass.config_entries.async_entries(include_disabled=False):
            since = self._failed_since.get(entry.entry_id)
            if entry.state is ConfigEntryState.LOADED:
                if since is not None:
                    self._loaded_at[entry.entry_id] = now
            elif entry.state in _FAILED_STATES or entry.entry_id in known:
                failed[entry.entry_id] = since or now
            elif since is not None:
                # The next attempt is running right now
                failed[entry.entry_id] = since
        self._failed_since = failed

    @callback
    def _async_check_device(
        self,
        device: dr.AnyDeviceEntry,
        entities: Iterable[er.RegistryEntry],
        before: ReportedAlarm | None,
        now: datetime,
    ) -> ReportedAlarm | None:
        """Return an alarm if all entities of a device have been unavailable for a while."""
        states = [
            state
            for entity in entities
            # Helpers attached to a device say nothing about it
            if entity.config_entry_id == device.config_entry_id
            and (state := self._hass.states.get(entity.entity_id)) is not None
        ]
        if any(state.state not in _SILENT_STATES for state in states):
            return None
        if before is not None:
            return before
        if not states or any(state.state == STATE_UNKNOWN for state in states):
            return None
        since = async_not_before_start(self._hass, max(state.last_changed for state in states))
        # After an integration has recovered, its devices get the time to do so as well
        since = max(since, self._loaded_at.get(device.config_entry_id, since))
        if now - since < self._patience:
            return None
        return ReportedAlarm(
            source=self.key,
            id=device.id,
            labels=make_labels(
                ALARM_DEVICE_OFFLINE, SEVERITY_WARNING, {LABEL_DEVICE_ID: device.id}
            ),
            annotations=async_make_annotations(
                self._hass,
                get_texts(self._hass).device_offline,
                async_device_name(self._hass, device),
                device_path(device.id),
            ),
            starts_at=since,
        )

    @callback
    def _async_integration_alarm(
        self, entry_id: str, before: ReportedAlarm | None
    ) -> ReportedAlarm:
        """Return the alarm for an integration that does not work."""
        if before is not None:
            return before
        entry = self._hass.config_entries.async_get_known_entry(entry_id)
        return ReportedAlarm(
            source=self.key,
            id=entry_id,
            labels=make_labels(
                ALARM_INTEGRATION_FAILED, SEVERITY_WARNING, {LABEL_CONFIG_ENTRY_ID: entry_id}
            ),
            annotations=async_make_annotations(
                self._hass,
                get_texts(self._hass).integration_failed,
                _with_integration(self._names.get(entry.domain, entry.domain), entry.title),
                integration_path(entry.domain, entry_id),
            ),
            starts_at=self._failed_since[entry_id],
        )


class RepairSource(AlarmSource):
    """Issues from the list of repairs that nobody has ignored."""

    key = "repair"

    def __init__(self, hass: HomeAssistant, entry: VinkConfigEntry) -> None:
        """Start without any texts."""
        super().__init__(hass, entry)
        self._names: dict[str, str] = {}
        self._titles: dict[str, str] = {}

    @callback
    def async_follow(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Follow the list of repairs."""

        @callback
        def _changed(_event: Event[ir.EventIssueRegistryUpdatedData]) -> None:
            update()

        return self._hass.bus.async_listen(ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, _changed)

    @callback
    def _async_issues(self) -> list[ir.IssueEntry]:
        """Return the issues that are shown as repairs, except those about Vink."""
        registry = ir.async_get(self._hass)
        return [
            issue
            for issue in registry.issues.values()
            if issue.active
            and issue.dismissed_version is None
            and issue.domain != DOMAIN
            and not registry.async_is_hidden(issue)
        ]

    async def async_prepare(self) -> None:
        """Load the titles of the issues."""
        issues = self._async_issues()
        self._names = await _async_integration_names(
            self._hass, {issue.issue_domain or issue.domain for issue in issues}
        )
        self._titles = await async_get_translations(
            self._hass,
            self._hass.config.language,
            "issues",
            {issue.domain for issue in issues},
        )

    @callback
    def async_find(self, known: Mapping[str, ReportedAlarm]) -> Iterable[ReportedAlarm]:
        """Return an alarm for every issue."""
        summary = get_texts(self._hass).repair
        alarms = [
            ReportedAlarm(
                source=self.key,
                # Two integrations may use the same ID
                id=f"{issue.domain}.{issue.issue_id}",
                labels=make_labels(
                    ALARM_REPAIR,
                    _ISSUE_SEVERITIES.get(issue.severity, SEVERITY_WARNING),
                    {LABEL_ISSUE_ID: f"{issue.domain}.{issue.issue_id}"},
                ),
                annotations=async_make_annotations(
                    self._hass, summary, self._title(issue), PATH_REPAIRS
                ),
                starts_at=issue.created,
            )
            for issue in self._async_issues()
        ]
        if async_time_since_start(self._hass) < REPAIR_GRACE:
            found = {alarm.id for alarm in alarms}
            alarms += [
                alarm
                for alarm in known.values()
                if alarm.id not in found and self._async_is_undecided(alarm.id)
            ]
        return alarms

    @callback
    def _async_is_undecided(self, alarm_id: str) -> bool:
        """Return whether nobody has said since the start if an issue still exists.

        Home Assistant remembers such issues without showing them. Its integration
        either creates the issue again, or deletes it.
        """
        domain, _, issue_id = alarm_id.partition(".")
        issue = ir.async_get(self._hass).async_get_issue(domain, issue_id)
        return issue is not None and not issue.active and issue.dismissed_version is None

    def _title(self, issue: ir.IssueEntry) -> str:
        """Return the title of an issue in the words of its integration."""
        key = issue.translation_key or issue.issue_id
        title = self._titles.get(f"component.{issue.domain}.issues.{key}.title", key)
        for name, value in (issue.translation_placeholders or {}).items():
            title = title.replace(f"{{{name}}}", str(value))
        # Home Assistant itself also creates issues for others
        domain = issue.issue_domain or issue.domain
        if domain == HOMEASSISTANT_DOMAIN:
            return title
        return _with_integration(self._names.get(domain, domain), title)


@callback
def async_get_sources(hass: HomeAssistant, entry: VinkConfigEntry) -> list[AlarmSource]:
    """Return the sources the user has turned on."""
    kinds: dict[str, type[AlarmSource]] = {
        CONF_SENSORS: SensorSource,
        CONF_BATTERIES: BatterySource,
        CONF_DEVICES: DeviceSource,
        CONF_REPAIRS: RepairSource,
    }
    return [source(hass, entry) for option, source in kinds.items() if entry.options.get(option)]
