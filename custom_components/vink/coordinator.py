"""DataUpdateCoordinator and SSE push manager for Vink."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
from time import monotonic
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import VinkApiClient, VinkApiError, VinkAuthError, VinkScopeError
from .const import (
    CONF_PERMISSIONS,
    CONF_POLLING_INTERVAL,
    CONF_RECORD_DETAILS,
    DEFAULT_POLLING_INTERVAL,
    DOMAIN,
    EVENT_TYPE_RESOLVED,
    EVENT_VINK,
    KIND_RESOLVED,
    MIN_POLLING_INTERVAL,
    POLLING_WHEN_SSE_CONNECTED,
    PUBLIC_EVENT_FIELDS,
    SEVERITIES,
    SEVERITY_WARNING,
    SSE_EVENT_ALARMS,
    SSE_EVENT_NOTIFICATION,
    SSE_RECONNECT_BASE_DELAY,
    SSE_RECONNECT_MAX_DELAY,
    SSE_REFRESH_COOLDOWN,
    UNREACHABLE_REPAIR_THRESHOLD,
)
from .data import VinkConfigEntry
from .errors import error_translation
from .models import VinkAlarms, VinkInfo, VinkMaintenance, VinkSilences, VinkSseEvent
from .repairs import clear_entry_issues, create_auth_issue, create_unreachable_issue

_LOGGER = logging.getLogger(__name__)

# Called with the type of a notification and what Vink sent
type VinkNotificationCallback = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class VinkData:
    """Aggregated snapshot of a Vink instance."""

    info: VinkInfo
    alarms: VinkAlarms
    silences: VinkSilences


def notification_type(payload: dict[str, Any]) -> str:
    """Return the event type of a notification: its severity, or that it is over."""
    if payload.get("art") == KIND_RESOLVED:
        return EVENT_TYPE_RESOLVED
    severity = str(payload.get("schwere"))
    return severity if severity in SEVERITIES else SEVERITY_WARNING


class VinkCoordinator(DataUpdateCoordinator[VinkData]):
    """Coordinate Vink data via SSE push with automatic polling fallback."""

    config_entry: VinkConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: VinkConfigEntry,
        client: VinkApiClient,
    ) -> None:
        """Initialize the Vink coordinator."""
        self.client = client
        self._polling_interval = timedelta(
            seconds=int(entry.options.get(CONF_POLLING_INTERVAL, DEFAULT_POLLING_INTERVAL))
        )
        self._sse_connected = False
        self._fetch_lock = asyncio.Lock()
        self._consecutive_failures = 0
        self._notification_listeners: list[VinkNotificationCallback] = []
        self._unsub_expiration: CALLBACK_TYPE | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=self._polling_interval,
        )
        # One change in Vink sends several events, answer them with one refresh
        self._outdated_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=SSE_REFRESH_COOLDOWN,
            immediate=False,
            function=self.async_refresh_alarms,
        )
        entry.async_on_unload(self._outdated_debouncer.async_shutdown)

    @property
    def sse_connected(self) -> bool:
        """Return whether the SSE event stream is currently connected."""
        return self._sse_connected

    @property
    def consecutive_failures(self) -> int:
        """Return number of consecutive failed contact attempts."""
        return self._consecutive_failures

    @property
    def confirmed(self) -> bool:
        """Only Vink can confirm the state of all its alarm sources."""
        return (
            self.last_update_success
            and self.data_or_none is not None
            and self.data.alarms.zahlen.gilt
        )

    def allows(self, permission: str) -> bool:
        """Use the last known grants while offline, including after a restart."""
        if (data := self.data_or_none) is not None:
            return data.info.allows(permission)
        grants = self.config_entry.data.get(CONF_PERMISSIONS)
        return grants is None or grants.get(permission) is True

    @property
    def record_details(self) -> bool:
        """Keep free text out of stored events unless both sides allow it."""
        return (
            self.data_or_none is not None
            and self.allows("details")
            and self.config_entry.options.get(CONF_RECORD_DETAILS) is True
        )

    @property
    def next_silence_end(self) -> datetime | None:
        """Return the next expiration outside maintenance."""
        if not (data := self.data_or_none):
            return None
        return data.silences.next_end(dt_util.utcnow())

    @property
    def maintenance(self) -> VinkMaintenance | None:
        """Return the maintenance that is running at this moment."""
        if (data := self.data_or_none) is None or (running := data.silences.wartung) is None:
            return None
        return running if running.until > dt_util.utcnow() else None

    @callback
    def async_add_notification_listener(self, listener: VinkNotificationCallback) -> CALLBACK_TYPE:
        """Register a listener for what Vink sends to phones."""
        self._notification_listeners.append(listener)

        @callback
        def _unsubscribe() -> None:
            self._notification_listeners.remove(listener)

        return _unsubscribe

    async def _async_fetch_alarms(self) -> dict[str, Any]:
        """Fetch alarms and silences at once, keyed by the fields of VinkData."""
        alarms, silences = await asyncio.gather(
            self.client.async_get_alarms(), self.client.async_get_silences()
        )
        return {"alarms": alarms, "silences": silences}

    async def _async_update_data(self) -> VinkData:
        """Fetch a complete snapshot from Vink."""
        async with self._fetch_lock:
            try:
                info, changes = await asyncio.gather(
                    self.client.async_get_info(), self._async_fetch_alarms()
                )
            except VinkApiError as err:
                key, placeholders = error_translation(err)
                if isinstance(err, VinkAuthError):
                    create_auth_issue(
                        self.hass,
                        self.config_entry,
                        insufficient_scope=isinstance(err, VinkScopeError),
                    )
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key=key
                    ) from err
                self._consecutive_failures += 1
                if self._consecutive_failures >= UNREACHABLE_REPAIR_THRESHOLD:
                    create_unreachable_issue(self.hass, self.config_entry)
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key=key,
                    translation_placeholders=placeholders,
                    # With a live connection the next poll would be far away
                    retry_after=MIN_POLLING_INTERVAL if self._sse_connected else None,
                ) from err

            if self.config_entry.data.get(CONF_PERMISSIONS) != info.freigaben:
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={**self.config_entry.data, CONF_PERMISSIONS: info.freigaben},
                )
            self._consecutive_failures = 0
            clear_entry_issues(self.hass, self.config_entry.entry_id)
            return VinkData(info=info, **changes)

    async def async_refresh_alarms(self) -> None:
        """Refresh alarms and silences immediately."""
        if self.data_or_none is not None:
            async with self._fetch_lock:
                try:
                    changes = await self._async_fetch_alarms()
                except VinkApiError as err:
                    _LOGGER.debug("Partial refresh failed: %s", err)
                else:
                    self.async_set_updated_data(replace(self.data, **changes))
                    return
        # An outdated alarm is worse than none, so this shows whether Vink answers at all
        await self.async_refresh()

    @callback
    def async_follow_expirations(self) -> None:
        """Refresh when a silence or maintenance ends."""
        self.config_entry.async_on_unload(self.async_add_listener(self._async_schedule_expiration))
        self.config_entry.async_on_unload(self._async_cancel_expiration)
        self._async_schedule_expiration()

    @callback
    def _async_cancel_expiration(self) -> None:
        """Stop waiting for the next expiration."""
        if self._unsub_expiration is not None:
            self._unsub_expiration()
            self._unsub_expiration = None

    @callback
    def _async_schedule_expiration(self) -> None:
        """Wait for the next silence or maintenance to expire."""
        self._async_cancel_expiration()
        ends = []
        if (maintenance := self.maintenance) is not None:
            ends.append(maintenance.until)
        if (silence := self.next_silence_end) is not None:
            ends.append(silence)
        if ends:
            self._unsub_expiration = async_track_point_in_utc_time(
                self.hass,
                HassJob(self._async_expired, cancel_on_shutdown=True),
                min(ends),
            )

    async def _async_expired(self, _now: datetime) -> None:
        """Show which alarms can notify again."""
        self._unsub_expiration = None
        self.async_update_listeners()
        await self.async_refresh_alarms()

    @callback
    def _set_sse_state(self, connected: bool) -> None:
        """Adjust polling interval based on whether SSE push is active."""
        if self._sse_connected == connected:
            return
        self._sse_connected = connected
        self.update_interval = POLLING_WHEN_SSE_CONNECTED if connected else self._polling_interval
        self._schedule_refresh()
        self.async_update_listeners()

    @callback
    def async_start_sse(self) -> None:
        """Start the SSE subscription, it ends with the config entry."""
        self.config_entry.async_create_background_task(
            self.hass,
            self._async_sse_loop(),
            f"{DOMAIN}_sse_{self.config_entry.entry_id}",
        )

    async def _async_sse_loop(self) -> None:
        """Maintain the SSE connection with exponential backoff."""
        delay = SSE_RECONNECT_BASE_DELAY

        def _on_connected() -> None:
            _LOGGER.debug("Connected to Vink SSE stream")
            self._set_sse_state(True)
            # Vink does not repeat events that were missed in the meantime
            self.config_entry.async_create_task(self.hass, self.async_refresh())

        while True:
            started = monotonic()
            try:
                async for sse_event in self.client.async_stream_events(on_connected=_on_connected):
                    self._handle_sse_event(sse_event)
                # Stream ended cleanly (e.g. Vink container restart)
                _LOGGER.debug("Vink SSE stream closed by server; reconnecting")
            except VinkAuthError as err:
                _LOGGER.warning("Vink rejected the API key of the SSE stream: %s", err)
                self._set_sse_state(False)
                create_auth_issue(
                    self.hass,
                    self.config_entry,
                    insufficient_scope=isinstance(err, VinkScopeError),
                )
                self.config_entry.async_start_reauth(self.hass)
                return
            except Exception as err:
                _LOGGER.debug("Vink SSE stream interrupted: %s", err)

            self._set_sse_state(False)
            if monotonic() - started > SSE_RECONNECT_MAX_DELAY:
                # It worked for a while, so this is not another failed attempt
                delay = SSE_RECONNECT_BASE_DELAY
            await asyncio.sleep(delay)
            delay = min(delay * 2.0, SSE_RECONNECT_MAX_DELAY)

    @callback
    def _handle_sse_event(self, sse_event: VinkSseEvent) -> None:
        """Dispatch an incoming SSE event to refreshes, entities, and HA bus."""
        _LOGGER.debug("Received Vink SSE event %s", sse_event.event_type)
        if sse_event.event_type == SSE_EVENT_NOTIFICATION:
            self._dispatch_notification(sse_event.data)
        if sse_event.event_type in (SSE_EVENT_ALARMS, SSE_EVENT_NOTIFICATION):
            self._outdated_debouncer.async_schedule_call()

    @callback
    def _dispatch_notification(self, payload: dict[str, Any]) -> None:
        """Fire HA bus event and notify event entity listeners."""
        event_type = notification_type(payload)
        if not self.record_details:
            payload = {k: v for k, v in payload.items() if k in PUBLIC_EVENT_FIELDS}
        self.hass.bus.async_fire(
            EVENT_VINK,
            {
                **payload,
                "entry_id": self.config_entry.entry_id,
                "instance_id": self.config_entry.unique_id,
                "event_type": event_type,
            },
        )
        for listener in list(self._notification_listeners):
            listener(event_type, payload)
