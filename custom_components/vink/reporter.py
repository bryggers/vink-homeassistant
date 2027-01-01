"""Report the alarms of Home Assistant to Vink.

Vink expects the complete list every time and tells people about what is new or
gone. So a mistake here either makes phones ring for nothing, or keeps an alarm
from anybody. Three rules follow from that:

- The list survives restarts. After a start it stays as it was until the states of
  all entities can be trusted, and nothing is sent before that.
- An alarm counts as delivered only when Vink has taken it. Until then it is sent
  again and again, and an urgent one goes to a phone without Vink after a minute.
- Whatever goes wrong while looking for alarms, the ones that are known stay.
"""

import asyncio
from collections import Counter, defaultdict
from collections.abc import Coroutine
from datetime import datetime
from functools import partial
import logging
from typing import Any

from homeassistant.core import CALLBACK_TYPE, Event, HassJob, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_entity_registry_updated_event,
    async_track_point_in_utc_time,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .alarms import AlarmKey, ReportedAlarm
from .api import VinkApiError, VinkAuthError, VinkConnectionError, VinkScopeError
from .const import (
    CHECK_INTERVAL,
    CONF_NOTIFY_ENTITIES,
    CONF_SENSORS,
    DOMAIN,
    FALLBACK_DELAY,
    MAX_REPORTED_ALARMS,
    REPORT_DELAY,
    REPORT_INTERVAL,
    REPORT_RETRY_DELAY,
    REPORT_STOP_TIMEOUT,
    SEVERITIES,
    STORAGE_SAVE_DELAY,
    STORAGE_VERSION,
    URGENT_SEVERITIES,
)
from .coordinator import VinkCoordinator
from .data import VinkConfigEntry
from .fallback import async_notify, compose_message
from .repairs import create_auth_issue
from .sources import AlarmSource, SensorSource, async_get_sources
from .startup import async_when_settled
from .texts import get_texts

_LOGGER = logging.getLogger(__name__)

# Source of the alarms that automations and people report through an action
SOURCE_ACTION = "action"


def _async_get_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the storage for the alarms of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True, atomic_writes=True)


async def async_remove_storage(hass: HomeAssistant, entry_id: str) -> None:
    """Forget the alarms of a config entry."""
    await _async_get_store(hass, entry_id).async_remove()


def _urgency(alarm: ReportedAlarm) -> tuple[int, datetime]:
    """Return a sort key that puts the worst alarms first, and older ones before newer."""
    return SEVERITIES.index(alarm.severity), alarm.starts_at


class VinkReporter:
    """Keep the list of alarms in Home Assistant, and bring it to Vink."""

    def __init__(
        self, hass: HomeAssistant, entry: VinkConfigEntry, coordinator: VinkCoordinator
    ) -> None:
        """Initialize the reporter with an empty list."""
        self._hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._store = _async_get_store(hass, entry.entry_id)
        self._sources = async_get_sources(hass, entry)

        self._alarms: dict[AlarmKey, ReportedAlarm] = {}
        # Alarms Vink has not taken yet, and since when they wait for that
        self._waiting: dict[AlarmKey, datetime] = {}
        # Changes awaiting acknowledgement also include edits and resolutions.
        # The revision prevents a late response from clearing newer changes.
        self._pending: dict[AlarmKey, int] = {}
        # Those of them that have been brought to a phone without Vink
        self._notified: set[AlarmKey] = set()
        # What the phones have heard last about alarms Vink has never heard of. It stays when
        # an alarm gets worse or better, because they still have to hear that it is over.
        self._told: dict[AlarmKey, ReportedAlarm] = {}
        # Those of them that are over, until a phone has taken that
        self._over: list[ReportedAlarm] = []
        self._notify_lock = asyncio.Lock()

        self._running = False
        self._stopped = False
        self._tasks: set[asyncio.Task[Any]] = set()
        self._unsubscribe: list[CALLBACK_TYPE] = []
        # The same for everything that depends on the entities in the options
        self._unfollow: list[CALLBACK_TYPE] = []
        # Numbers of the current list and of the one Vink has
        self._revision = 0
        self._sent_revision = -1
        self._failing = False
        self._online = self._connections()
        self._send_lock = asyncio.Lock()
        self._send_at = 0.0
        self._cancel_send: CALLBACK_TYPE | None = None
        self._cancel_fallback: CALLBACK_TYPE | None = None

    # Life cycle

    async def async_start(self) -> None:
        """Take over the list from before, and begin once states can be trusted."""
        saved = await self._store.async_load() or {}
        for pending in saved.get("pending", []):
            match pending:
                case [str(source), str(key)]:
                    self._pending[source, key] = 0
                case _:
                    _LOGGER.warning("Ignoring a damaged pending alarm identifier")
        for data in saved.get("alarms", []):
            try:
                alarm = ReportedAlarm.from_dict(data)
                waiting, notified = data["waiting"], data["notified"]
            except KeyError, TypeError, ValueError:
                _LOGGER.exception("Ignoring a stored alarm that is damaged")
                continue
            self._alarms[alarm.key] = alarm
            if waiting:
                self._pending[alarm.key] = 0
                self._waiting[alarm.key] = dt_util.utcnow()
            if notified:
                self._notified.add(alarm.key)
            if data.get("told", notified):
                self._told[alarm.key] = alarm

        self._entry.async_on_unload(self.async_stop)
        self._async_follow_entities()
        self._unsubscribe.append(async_when_settled(self._hass, self._async_begin))

    @callback
    def _async_begin(self) -> None:
        """Begin to look for alarms, and to send them."""
        self._running = True
        # Nobody could have delivered anything until now
        self._waiting = dict.fromkeys(self._waiting, dt_util.utcnow())
        # What was watched before the options changed is no alarm anymore
        active = {SOURCE_ACTION, *(source.key for source in self._sources)}
        for alarm in [alarm for alarm in self._alarms.values() if alarm.source not in active]:
            self._async_drop(alarm.key)

        self._online = self._connections()
        self._async_follow_entities()
        self._unsubscribe += [
            self._coordinator.async_add_listener(self._async_connection_changed),
            async_track_time_interval(
                self._hass, self._async_tick, CHECK_INTERVAL, cancel_on_shutdown=True
            ),
            async_track_time_interval(
                self._hass, self._async_send_regularly, REPORT_INTERVAL, cancel_on_shutdown=True
            ),
        ]
        self._async_warn_about_missing_entities()
        self._async_run(self._async_check_first())

    async def async_stop(self) -> None:
        """Stop everything, and keep the list for the next time.

        A report that is on its way arrives before this is done. Vink might take it
        after the next one otherwise, and bring back alarms that are over.
        """
        if self._stopped:
            return
        self._running = False
        self._stopped = True
        self._async_cancel_timers()
        for unsubscribe in (*self._unsubscribe, *self._unfollow):
            unsubscribe()
        if self._tasks:
            _, pending = await asyncio.wait(self._tasks, timeout=REPORT_STOP_TIMEOUT)
            for task in pending:
                task.cancel()
        await self._store.async_save(self._async_get_data())

    @callback
    def _async_cancel_timers(self) -> None:
        """Forget what was planned."""
        for cancel in (self._cancel_send, self._cancel_fallback):
            if cancel is not None:
                cancel()
        self._cancel_send = self._cancel_fallback = None

    @callback
    def _async_run(self, coroutine: Coroutine[Any, Any, Any]) -> None:
        """Run something that must not be interrupted when the entry is unloaded."""
        task = self._entry.async_create_task(
            self._hass, coroutine, f"{DOMAIN}_reporter_{self._entry.entry_id}"
        )
        if not task.done():
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    @callback
    def _async_get_data(self) -> dict[str, Any]:
        """Return the list for the storage."""
        return {
            "pending": list(self._pending),
            "alarms": [
                {
                    **alarm.to_dict(),
                    "waiting": key in self._waiting,
                    "notified": key in self._notified,
                    "told": key in self._told,
                }
                for key, alarm in self._alarms.items()
            ],
        }

    @callback
    def _async_warn_about_missing_entities(self) -> None:
        """Point out what cannot work, because it would be noticed too late."""
        for option in (CONF_SENSORS, CONF_NOTIFY_ENTITIES):
            for entity_id in self._entry.options.get(option, []):
                if self._hass.states.get(entity_id) is None:
                    _LOGGER.warning(
                        "%s does not exist, choose another one in the options of Vink", entity_id
                    )

    @property
    def _notify_entities(self) -> list[str]:
        """Return the phones to use without Vink."""
        if not self._coordinator.allows("ersatzweg"):
            return []
        entity_ids: list[str] = self._entry.options.get(CONF_NOTIFY_ENTITIES, [])
        return entity_ids

    @callback
    def _async_follow_entities(self) -> None:
        """Follow the entities in the options, and what the sources need to know."""
        for unsubscribe in self._unfollow:
            unsubscribe()
        entity_ids = {*self._entry.options.get(CONF_SENSORS, []), *self._notify_entities}
        self._unfollow = [
            async_track_entity_registry_updated_event(
                self._hass, entity_ids, self._async_entity_updated
            )
        ]
        if self._running:
            self._unfollow += [
                source.async_follow(partial(self._async_check_soon, source))
                for source in self._sources
            ]

    @callback
    def _async_entity_updated(self, event: Event[Any]) -> None:
        """Keep the options right when a sensor or a phone gets another entity ID.

        Several entities of a device are often renamed at once, so this must not miss
        anything, as it would while the entry is reloaded.
        """
        if event.data["action"] == "remove":
            # Nobody is left who could end the alarm of this sensor
            key = (SensorSource.key, event.data["entity_id"])
            if key in self._alarms:
                self._async_drop(key)
                self._async_changed()
            return
        if (old_entity_id := event.data.get("old_entity_id")) is None:
            return
        options = dict(self._entry.options)
        for option in (CONF_SENSORS, CONF_NOTIFY_ENTITIES):
            if option in options:
                options[option] = [
                    event.data["entity_id"] if entity_id == old_entity_id else entity_id
                    for entity_id in options[option]
                ]
        self._hass.config_entries.async_update_entry(self._entry, options=options)
        self._async_follow_entities()
        if self._running:
            self._async_run(self._async_check(*self._sources))

    # The list

    @callback
    def async_report(self, alarm: ReportedAlarm) -> None:
        """Add an alarm that was reported through an action, or update it."""
        self._async_set(alarm)
        self._async_changed()

    @callback
    def async_resolve(self, *, alarm_id: str | None = None, name: str | None = None) -> int:
        """End alarms that were reported through an action, and return how many."""
        resolved = [
            alarm.key
            for alarm in self._alarms.values()
            if alarm.source == SOURCE_ACTION and (alarm.id == alarm_id or alarm.name == name)
        ]
        for key in resolved:
            self._async_drop(key)
        if resolved:
            self._async_changed()
        return len(resolved)

    @callback
    def async_get(self, alarm_id: str) -> ReportedAlarm | None:
        """Return an alarm that was reported through an action."""
        return self._alarms.get((SOURCE_ACTION, alarm_id))

    @callback
    def _async_set(self, alarm: ReportedAlarm) -> None:
        """Put an alarm on the list, in place of the one with the same key."""
        before = self._alarms.get(alarm.key)
        if alarm != before:
            self._pending[alarm.key] = self._revision + 1
        self._alarms[alarm.key] = alarm
        if before is None or before.labels != alarm.labels:
            # With other labels it is another alarm for Vink
            self._waiting[alarm.key] = dt_util.utcnow()
            self._notified.discard(alarm.key)
            if alarm.severity not in URGENT_SEVERITIES:
                self._async_end_on_phones(alarm.key)

    @callback
    def _async_drop(self, key: AlarmKey) -> None:
        """Take an alarm off the list."""
        self._pending[key] = self._revision + 1
        del self._alarms[key]
        self._waiting.pop(key, None)
        self._notified.discard(key)
        self._async_end_on_phones(key)

    @callback
    def _async_end_on_phones(self, key: AlarmKey) -> None:
        """Remember to say that an alarm is over, if only the phones know about it."""
        if (alarm := self._told.pop(key, None)) is not None:
            self._over.append(alarm)

    @callback
    def _async_changed(self) -> None:
        """Save the list, and send it soon."""
        self._revision += 1
        self._coordinator.async_update_listeners()
        self._async_save()
        self._async_schedule_send(REPORT_DELAY.total_seconds())
        self._async_schedule_fallback()
        if self._over:
            self._async_run(self._async_notify_over())

    @callback
    def _async_save(self) -> None:
        """Write the list to the storage, several changes at once."""
        self._store.async_delay_save(self._async_get_data, STORAGE_SAVE_DELAY)

    # Looking for alarms

    @callback
    def _async_check_soon(self, source: AlarmSource) -> None:
        """Ask a source again because something has changed there."""
        self._async_run(self._async_check(source))

    @callback
    def _async_tick(self, _now: datetime) -> None:
        """Ask all sources again."""
        if self._over:
            # No phone has taken it the last time
            self._async_run(self._async_notify_over())
        self._async_drop_expired()
        self._async_run(self._async_check(*self._sources))

    async def _async_check_first(self) -> None:
        """Ask all sources for the first time, and send the list in any case."""
        self._async_drop_expired()
        await self._async_check(*self._sources)
        self._async_changed()

    async def _async_check(self, *sources: AlarmSource) -> None:
        """Bring the list up to date with what the sources find."""
        for source in sources:
            try:
                await source.async_prepare()
                if not self._running or self._hass.is_stopping:
                    # Entities disappear while Home Assistant stops, that is no news
                    return
                known = {
                    alarm.id: alarm for alarm in self._alarms.values() if alarm.source == source.key
                }
                found = {alarm.id: alarm for alarm in source.async_find(known)}
            except Exception:
                _LOGGER.exception("Could not look for alarms of the source %s", source.key)
                continue
            if found == known:
                continue
            for alarm_id in known.keys() - found.keys():
                self._async_drop((source.key, alarm_id))
            for alarm in found.values():
                self._async_set(alarm)
            self._async_changed()

    @callback
    def _async_drop_expired(self) -> None:
        """End alarms that were only reported for a certain time."""
        now = dt_util.utcnow()
        expired = [
            alarm.key
            for alarm in self._alarms.values()
            if alarm.expires_at is not None and alarm.expires_at <= now
        ]
        for key in expired:
            self._async_drop(key)
        if expired:
            self._async_changed()

    # Sending

    @property
    def pending_count(self) -> int:
        """Return the number of alarm changes still to be confirmed."""
        return len(self._pending)

    @property
    def last_report_success(self) -> bool | None:
        """Until the first attempt there is no result."""
        if self._failing:
            return False
        return True if self._sent_revision >= 0 else None

    @property
    def up_to_date(self) -> bool:
        """Only a successful transfer of the latest complete list counts."""
        return (
            self.last_report_success is True
            and not self._pending
            and self._sent_revision == self._revision
        )

    def _connections(self) -> tuple[bool, bool, bool]:
        """Return polling, live connection and reporting access for retry decisions."""
        return (
            self._coordinator.last_update_success,
            self._coordinator.sse_connected,
            self._coordinator.allows("melden"),
        )

    @callback
    def _async_connection_changed(self) -> None:
        """Send the list again after an interruption."""
        before, self._online = self._online, self._connections()
        if any(now and not then for now, then in zip(self._online, before, strict=True)):
            self._async_schedule_send(REPORT_DELAY.total_seconds())

    @callback
    def _async_schedule_send(self, delay: float) -> None:
        """Send the list after a delay, unless that will happen sooner anyway."""
        if not self._running:
            return
        send_at = self._hass.loop.time() + delay
        if self._cancel_send is not None:
            if self._send_at <= send_at:
                return
            self._cancel_send()
        self._send_at = send_at
        self._cancel_send = async_call_later(
            self._hass, delay, HassJob(self._async_send_now, cancel_on_shutdown=True)
        )

    @callback
    def _async_send_now(self, _now: datetime) -> None:
        """Send the list because of a change, or because the last attempt failed."""
        self._cancel_send = None
        self._async_run(self._async_send())

    @callback
    def _async_send_regularly(self, _now: datetime) -> None:
        """Send the list so that Vink and Home Assistant cannot drift apart."""
        self._async_run(self._async_send())

    async def _async_send(self) -> bool:
        """Send the list, and return whether Vink has taken it."""
        async with self._send_lock:
            if not self._running or self._hass.is_stopping:
                return False
            if not self._coordinator.allows("melden"):
                return False
            revision = self._revision
            alarms = sorted(self._alarms.values(), key=_urgency)
            if len(alarms) > MAX_REPORTED_ALARMS:
                _LOGGER.warning(
                    "Vink only gets the worst %s of %s alarms", MAX_REPORTED_ALARMS, len(alarms)
                )
                del alarms[MAX_REPORTED_ALARMS:]
            try:
                result = await self._coordinator.client.async_put_alarms(
                    [alarm.to_payload() for alarm in alarms]
                )
            except VinkApiError as err:
                self._async_not_delivered(err)
                self._coordinator.async_update_listeners()
                if isinstance(err, VinkScopeError):
                    await self._coordinator.async_refresh()
                return False
            self._async_delivered(alarms, revision)
        if self._stopped:
            return True
        if not self._coordinator.last_update_success:
            await self._coordinator.async_refresh()
        elif (result.neu or result.behoben) and not self._coordinator.sse_connected:
            await self._coordinator.async_refresh_alarms()
        return True

    @callback
    def _async_delivered(self, alarms: list[ReportedAlarm], revision: int) -> None:
        """Note what Vink knows now."""
        if self._failing:
            _LOGGER.info("Vink takes the alarms of Home Assistant again")
        self._failing = False
        self._sent_revision = revision
        sent_keys = {alarm.key for alarm in alarms}
        pending = {
            key: rev
            for key, rev in self._pending.items()
            if rev > revision or (key in self._alarms and key not in sent_keys)
        }
        # Alarms displaced by the size limit also need to be sent later.
        for key in self._alarms.keys() - sent_keys:
            pending.setdefault(key, revision)
        changed = self._pending != pending
        self._pending = pending
        self._coordinator.async_update_listeners()
        delivered = {
            sent.key
            for sent in alarms
            # It may have changed or ended while it was on its way
            if sent.key in self._waiting and self._alarms[sent.key].labels == sent.labels
        }
        if delivered:
            for key in delivered:
                del self._waiting[key]
                self._told.pop(key, None)
            self._notified -= delivered
            self._async_schedule_fallback()
        if delivered or changed:
            self._async_save()

    @callback
    def _async_not_delivered(self, err: VinkApiError) -> None:
        """Try again later, and say why, but only once."""
        if not self._failing:
            _LOGGER.warning("Vink does not take the alarms of Home Assistant: %s", err)
        self._failing = True
        # A revoked reporting grant leaves read access intact.
        if isinstance(err, VinkScopeError):
            return
        if isinstance(err, VinkAuthError):
            create_auth_issue(self._hass, self._entry)
            self._entry.async_start_reauth(self._hass)
        elif isinstance(err, VinkConnectionError) and self._revision != self._sent_revision:
            self._async_schedule_send(REPORT_RETRY_DELAY.total_seconds())

    # Without Vink

    @callback
    def _async_schedule_fallback(self) -> None:
        """Wait until the first urgent alarm has not been delivered for too long."""
        if self._cancel_fallback is not None:
            self._cancel_fallback()
            self._cancel_fallback = None
        if not self._running or not self._notify_entities:
            return
        if waiting := [since for key, since in self._waiting.items() if self._is_for_fallback(key)]:
            self._cancel_fallback = async_track_point_in_utc_time(
                self._hass,
                HassJob(self._async_use_fallback, cancel_on_shutdown=True),
                min(waiting) + FALLBACK_DELAY,
            )

    def _is_for_fallback(self, key: AlarmKey) -> bool:
        """Return whether a phone should ring for an alarm Vink does not know."""
        return key not in self._notified and self._alarms[key].severity in URGENT_SEVERITIES

    @callback
    def _async_use_fallback(self, _now: datetime) -> None:
        """Bring urgent alarms to a phone, if Vink still does not take them."""
        self._cancel_fallback = None
        self._async_run(self._async_send_or_notify())

    async def _async_send_or_notify(self) -> None:
        """Try to reach Vink once more, then do without it."""
        await self._async_send()
        if not self._running or self._hass.is_stopping or not self._notify_entities:
            return
        now = dt_util.utcnow()
        overdue: defaultdict[str, list[ReportedAlarm]] = defaultdict(list)
        for key, since in self._waiting.items():
            if self._is_for_fallback(key) and since + FALLBACK_DELAY <= now:
                alarm = self._alarms[key]
                overdue[alarm.name].append(alarm)
        texts = get_texts(self._hass)
        for group in overdue.values():
            async with self._notify_lock:
                # Some may be over since the phones took the ones before
                alarms = [alarm for alarm in group if self._alarms.get(alarm.key) is alarm]
                if not alarms:
                    continue
                keys = {alarm.key for alarm in alarms}
                # First of all, so that nothing can lead to a second notification
                self._notified |= keys
                before = {key: self._told[key] for key in keys & self._told.keys()}
                self._told.update({alarm.key: alarm for alarm in alarms})
                self._async_save()
                message = compose_message(
                    texts, ((alarm.labels, alarm.annotations) for alarm in alarms)
                )
                if not await async_notify(
                    self._hass, self._notify_entities, alarms[0].summary, message
                ):
                    # Nobody knows about them yet, so they have to wait once more
                    self._notified -= keys
                    self._over = [alarm for alarm in self._over if alarm not in alarms]
                    for key in keys:
                        self._told.pop(key, None)
                    for key, alarm in before.items():
                        if key in self._alarms:
                            self._told[key] = alarm
                        else:
                            self._over.append(alarm)
                    for key in keys & self._waiting.keys():
                        self._waiting[key] = dt_util.utcnow()
        self._notified &= self._alarms.keys()
        self._async_save()
        self._async_schedule_fallback()

    async def _async_notify_over(self) -> None:
        """Tell the phones that alarms are over which Vink has never heard of."""
        async with self._notify_lock:
            over: defaultdict[str, list[ReportedAlarm]] = defaultdict(list)
            for alarm in self._over:
                over[alarm.name].append(alarm)
            self._over = []
            if not self._notify_entities:
                return
            texts = get_texts(self._hass)
            for alarms in over.values():
                if not await async_notify(
                    self._hass,
                    self._notify_entities,
                    texts.resolved.format(title=alarms[0].summary),
                    compose_message(texts, ((alarm.labels, alarm.annotations) for alarm in alarms)),
                ):
                    # The next check tries it again
                    self._over += alarms

    @callback
    def async_get_statistics(self) -> dict[str, Any]:
        """Return numbers for the diagnostics."""
        return {
            "running": self._running,
            "sources": [source.key for source in self._sources],
            "alarms_by_source": Counter(alarm.source for alarm in self._alarms.values()),
            "alarms_by_severity": Counter(alarm.severity for alarm in self._alarms.values()),
            "waiting_count": len(self._waiting),
            "pending_count": self.pending_count,
            "notified_count": len(self._notified),
            "last_report_success": self.last_report_success,
        }
