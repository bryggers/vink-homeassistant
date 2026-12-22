"""Find out when the states of Home Assistant can be trusted after a start."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    HassJob,
    HomeAssistant,
    async_noop,
    callback,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.signal_type import SignalType

from .const import DOMAIN, STARTUP_GRACE

_KEY_SETTLED: HassKey[datetime | None] = HassKey(f"{DOMAIN}_settled")
_SIGNAL_SETTLED: SignalType[()] = SignalType(f"{DOMAIN}_settled")


@callback
def async_watch_startup(hass: HomeAssistant) -> None:
    """Wait until Home Assistant has started, and a little longer.

    Right after a start, many entities are unknown, unavailable, or on for a moment.
    An integration that is added to a running Home Assistant does not have to wait.
    """
    if hass.state is CoreState.running:
        hass.data[_KEY_SETTLED] = datetime.min.replace(tzinfo=UTC)
        return
    hass.data[_KEY_SETTLED] = None

    @callback
    def _settled(_now: datetime) -> None:
        hass.data[_KEY_SETTLED] = dt_util.utcnow()
        async_dispatcher_send(hass, _SIGNAL_SETTLED)

    @callback
    def _started(_hass: HomeAssistant) -> None:
        async_call_later(hass, STARTUP_GRACE, HassJob(_settled, cancel_on_shutdown=True))

    async_at_started(hass, _started)


@callback
def async_time_since_start(hass: HomeAssistant) -> timedelta:
    """Return for how long states can be trusted, which is forever without a start."""
    settled_at = hass.data[_KEY_SETTLED]
    return dt_util.utcnow() - settled_at if settled_at is not None else timedelta()


@callback
def async_not_before_start(hass: HomeAssistant, point_in_time: datetime) -> datetime:
    """Return since when something can have been the case, going by the last start.

    Times from before cannot be trusted. After a power failure, a computer without a
    battery for its clock starts with a time in the past, and leaps forward later.
    """
    settled_at = hass.data[_KEY_SETTLED]
    return point_in_time if settled_at is None else max(point_in_time, settled_at)


@callback
def async_when_settled(hass: HomeAssistant, target: Callable[[], None]) -> CALLBACK_TYPE:
    """Call the target now, or once states can be trusted."""
    if hass.data[_KEY_SETTLED] is not None:
        target()
        return async_noop
    return async_dispatcher_connect(hass, _SIGNAL_SETTLED, target)
