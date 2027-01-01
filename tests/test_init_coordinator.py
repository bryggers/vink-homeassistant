"""Tests for integration setup, unload, coordinator, SSE push, and repairs."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.api import (
    VinkAuthError,
    VinkConnectionError,
    VinkScopeError,
)
from custom_components.vink.const import (
    DOMAIN,
    EVENT_VINK,
    POLLING_WHEN_SSE_CONNECTED,
)
from custom_components.vink.models import VinkSseEvent
from custom_components.vink.repairs import auth_issue_id, unreachable_issue_id
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .conftest import (
    ALARM_BATTERY,
    API,
    BASE_URL,
    INFO_PAYLOAD,
    INSTANCE_ID,
    advance,
    alarms_payload,
    make_entry,
    mock_standard_endpoints,
    requests,
    setup_entry,
)

STREAM = "custom_components.vink.api.VinkApiClient.async_stream_events"
NOTIFICATION: dict[str, Any] = {
    "art": "alarm",
    "name": "WasserErkannt",
    "titel": "Wasser erkannt",
    "text": "Melder Keller",
    "schwere": "critical",
    "feuernd": 1,
    "behoben": 0,
    "alarm_ids": [31],
    "link": "https://vink.example.net/alarm/31",
}

type FakeStream = Callable[..., AsyncIterator[VinkSseEvent]]


@pytest.fixture(autouse=True)
def fast_reconnect() -> Any:
    """Do not wait for real between two attempts."""
    with (
        patch("custom_components.vink.coordinator.SSE_RECONNECT_BASE_DELAY", 0.01),
        patch("custom_components.vink.coordinator.SSE_REFRESH_COOLDOWN", 0.01),
    ):
        yield


@pytest.mark.usefixtures("disable_sse")
async def test_setup_device_and_unload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test one service device per instance, which follows updates of Vink."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    [device] = dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
    assert device.identifiers == {(DOMAIN, INSTANCE_ID)}
    assert device.name == "Vink (Musterhaus)"
    assert device.sw_version == "0.2.0"
    assert device.entry_type is dr.DeviceEntryType.SERVICE

    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock, info={**INFO_PAYLOAD, "version": "0.3.0"})
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    [device] = dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
    assert device.sw_version == "0.3.0"

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert not hass.config_entries.async_loaded_entries(DOMAIN)


@pytest.mark.usefixtures("disable_sse")
@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://vink.example.net/", "https://vink.example.net"),
        (None, BASE_URL),
        ("kaputt", BASE_URL),
        # Without its public address, Vink names itself like this
        ("http://localhost:3300", BASE_URL),
        ("http://127.0.0.1:3300", BASE_URL),
        ("http://[::1]:3300", BASE_URL),
    ],
)
async def test_configuration_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    link: str | None,
    expected: str,
) -> None:
    """Test the device opens Vink at the address for browsers, if there is one."""
    info = {**INFO_PAYLOAD, "link": link, "haushalt_name": None}
    await setup_entry(hass, aioclient_mock, mock_config_entry, info=info)
    [device] = dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
    assert device.configuration_url == expected
    assert device.name == "Vink"


@pytest.mark.usefixtures("disable_sse")
@pytest.mark.parametrize(("status", "key"), [(401, "auth_failed"), (403, "auth_failed_scope")])
async def test_rejected_key_creates_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    status: int,
    key: str,
) -> None:
    """Test a rejected key asks for a new one, and removing the entry cleans up."""
    mock_config_entry.add_to_hass(hass)
    for path in ("info", "alarme", "stumm"):
        aioclient_mock.get(f"{API}/{path}", status=status, json={"fehler": "Nein"})
    aioclient_mock.put(f"{API}/alarme", status=status, json={"fehler": "Nein"})
    aioclient_mock.delete(f"{API}/verbund/home_assistant", status=status, json={"fehler": "Nein"})

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    issue = issue_registry.async_get_issue(DOMAIN, auth_issue_id(mock_config_entry.entry_id))
    assert issue is not None
    assert issue.translation_key == key
    assert issue.translation_placeholders == {"name": "Vink (Musterhaus)", "url": BASE_URL}
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    assert not issue_registry.async_get_issue(DOMAIN, auth_issue_id(mock_config_entry.entry_id))


async def test_setup_without_vink(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the entry loads while Vink is away, and is complete once it is back."""
    running = asyncio.Event()

    async def _stream(_self: Any, *, on_connected: Any = None) -> AsyncIterator[VinkSseEvent]:
        if not running.is_set():
            await running.wait()
            raise VinkConnectionError("not up yet")
        on_connected()
        await asyncio.Event().wait()
        yield VinkSseEvent("nie", {})

    mock_config_entry.add_to_hass(hass)
    for path in ("info", "alarme", "stumm"):
        aioclient_mock.get(f"{API}/{path}", exc=aiohttp.ClientError("down"))
    with patch(STREAM, new=_stream):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.LOADED
        [device] = dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
        assert device.name == "Vink (Musterhaus)"
        assert device.sw_version is None
        states = [state for state in hass.states.async_all() if "musterhaus" in state.entity_id]
        local = {
            state.entity_id: state.state for state in states if state.state != STATE_UNAVAILABLE
        }
        assert local == {
            "sensor.vink_musterhaus_pending_reports": "0",
            "sensor.vink_musterhaus_last_confirmed_status": "unknown",
            "binary_sensor.vink_musterhaus_alarm_status_confirmed": "off",
            "binary_sensor.vink_musterhaus_last_transfer_successful": "unknown",
            "binary_sensor.vink_musterhaus_live_connection": "off",
        }
        assert len(states) == 22

        aioclient_mock.clear_requests()
        mock_standard_endpoints(aioclient_mock)
        running.set()
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        state = hass.states.get("sensor.vink_musterhaus_active_alarms")
        assert state is not None
        assert state.state == "2"
        [device] = dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
        assert device.sw_version == "0.2.0"
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.usefixtures("disable_sse")
@pytest.mark.parametrize(
    "answer", [{"exc": aiohttp.ClientError("down")}, {"status": 500, "json": {"fehler": "Oje"}}]
)
async def test_unreachable_repair_threshold_and_recovery(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    answer: dict[str, Any],
) -> None:
    """Test three failures in a row create a repair, and success removes it."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator
    issue_id = unreachable_issue_id(mock_config_entry.entry_id)

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/alarme", **answer)
    mock_standard_endpoints(aioclient_mock)
    for failures in range(1, 4):
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
        await coordinator.async_refresh()
        assert coordinator.consecutive_failures == failures
        assert coordinator.last_update_success is False
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock)
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("disable_sse")
async def test_partial_refresh(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test alarms are refreshed on their own, and never stay outdated."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator._set_sse_state(True)

    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock, alarme=alarms_payload(ALARM_BATTERY))
    await coordinator.async_refresh_alarms()
    assert coordinator.data.alarms.zahlen.laut == 1
    assert [call[1].path for call in aioclient_mock.mock_calls] == [
        "/api/v1/alarme",
        "/api/v1/stumm",
    ]

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/alarme", exc=aiohttp.ClientError("down"))
    mock_standard_endpoints(aioclient_mock)
    await coordinator.async_refresh_alarms()
    assert coordinator.last_update_success is False

    # Not only after half an hour, although there is a live connection
    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock)
    await advance(hass, freezer, 31)
    assert coordinator.last_update_success is True
    assert coordinator.data.alarms.zahlen.laut == 2


@pytest.mark.usefixtures("disable_sse")
async def test_refresh_of_alarms_without_any_data(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test an action that works although Vink was away before loads everything."""
    mock_config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{API}/info", exc=aiohttp.ClientError("down"))
    mock_standard_endpoints(aioclient_mock)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    coordinator = mock_config_entry.runtime_data.coordinator
    assert coordinator.data_or_none is None

    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock)
    await coordinator.async_refresh_alarms()
    assert coordinator.last_update_success is True
    assert coordinator.data.info.version == "0.2.0"


def stream_of(*events: VinkSseEvent, sent: asyncio.Event) -> FakeStream:
    """Return a stream that sends some events and stays open."""

    async def _stream(_self: Any, *, on_connected: Any = None) -> AsyncIterator[VinkSseEvent]:
        on_connected()
        for event in events:
            yield event
        sent.set()
        await asyncio.Event().wait()

    return _stream


async def test_sse_push_refreshes_and_fires_events(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test events update the data at once and reach the bus and the event entity."""
    mock_config_entry = make_entry(options={"record_details": True})
    received: list[Event[Any]] = async_capture_events(hass, EVENT_VINK)
    sent = asyncio.Event()
    stream = stream_of(
        VinkSseEvent("alarme", {}),
        VinkSseEvent("mitteilung", NOTIFICATION),
        VinkSseEvent("mitteilung", {**NOTIFICATION, "art": "entwarnung"}),
        VinkSseEvent("etwas_neues", {}),
        sent=sent,
    )
    with patch(STREAM, new=stream):
        await setup_entry(hass, aioclient_mock, mock_config_entry)
        coordinator = mock_config_entry.runtime_data.coordinator
        assert sent.is_set()
        assert coordinator.sse_connected is True
        assert coordinator.update_interval == POLLING_WHEN_SSE_CONNECTED

        assert [event.data["event_type"] for event in received] == ["critical", "resolved"]
        assert received[0].data == {
            **NOTIFICATION,
            "entry_id": mock_config_entry.entry_id,
            "instance_id": INSTANCE_ID,
            "event_type": "critical",
        }
        event_state = hass.states.get("event.vink_musterhaus_notification")
        assert event_state is not None
        assert event_state.attributes["event_type"] == "resolved"
        assert event_state.attributes["titel"] == "Wasser erkannt"

        # Everything is loaded at setup and after connecting. All the events
        # together lead to one more refresh, which does not ask for the info.
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        assert len(requests(aioclient_mock, "GET", "/info")) == 2
        for path in ("/alarme", "/stumm"):
            assert len(requests(aioclient_mock, "GET", path)) == 3

        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_sse_reconnects_and_catches_up(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test interruptions fall back to polling, and every connection reloads all."""
    attempts = 0
    intervals: list[timedelta | None] = []
    connected = asyncio.Event()

    async def _flaky_stream(_self: Any, *, on_connected: Any = None) -> AsyncIterator[VinkSseEvent]:
        nonlocal attempts
        attempts += 1
        intervals.append(mock_config_entry.runtime_data.coordinator.update_interval)
        if attempts == 1:
            raise VinkConnectionError("dropped")
        on_connected()
        if attempts == 2:
            # The server closes the connection, like during a restart
            return
        if attempts == 3:
            raise ValueError("line too long")
        connected.set()
        await asyncio.Event().wait()
        yield VinkSseEvent("nie", {})

    with patch(STREAM, new=_flaky_stream):
        await setup_entry(hass, aioclient_mock, mock_config_entry)
        await asyncio.wait_for(connected.wait(), timeout=5)
        await hass.async_block_till_done()
        assert attempts == 4
        assert intervals == [timedelta(seconds=300)] * 4
        assert mock_config_entry.runtime_data.coordinator.sse_connected is True
        assert len(requests(aioclient_mock, "GET", "/info")) == 4
        # Polling worked all the time, so there is nothing to repair
        assert not issue_registry.issues
        await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_backoff_starts_over_after_a_stable_connection(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the delay grows while Vink is away, and only then."""
    delays: list[float] = []
    now = 1000.0
    # Seconds each connection lasts
    durations = iter([0.0, 0.0, 0.0, 120.0, 0.0])
    done = asyncio.Event()

    async def _stream(_self: Any, *, on_connected: Any = None) -> AsyncIterator[VinkSseEvent]:
        nonlocal now
        now += next(durations)
        raise VinkConnectionError("dropped")
        yield VinkSseEvent("nie", {})

    real_sleep = asyncio.sleep

    async def _sleep(delay: float) -> None:
        if delay == 0:
            await real_sleep(0)
            return
        delays.append(delay)
        if len(delays) == 5:
            done.set()
            await asyncio.Event().wait()

    with (
        patch(STREAM, new=_stream),
        patch("custom_components.vink.coordinator.SSE_RECONNECT_BASE_DELAY", 2.0),
        patch("custom_components.vink.coordinator.asyncio.sleep", new=_sleep),
        patch("custom_components.vink.coordinator.monotonic", side_effect=lambda: now),
    ):
        await setup_entry(hass, aioclient_mock, mock_config_entry)
        await done.wait()
    assert delays == [2.0, 4.0, 8.0, 2.0, 4.0]
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (VinkAuthError("revoked", status=401), "auth_failed"),
        (VinkScopeError("scope", status=403), "auth_failed_scope"),
    ],
)
async def test_sse_stops_when_the_key_is_rejected(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    key: str,
) -> None:
    """Test a revoked key asks for a new one instead of trying forever."""
    attempts = 0

    async def _rejected(_self: Any, *, on_connected: Any = None) -> AsyncIterator[VinkSseEvent]:
        nonlocal attempts
        attempts += 1
        raise error
        yield VinkSseEvent("nie", {})

    with patch(STREAM, new=_rejected):
        await setup_entry(hass, aioclient_mock, mock_config_entry)
        await asyncio.sleep(0.05)
    assert attempts == 1
    issue = issue_registry.async_get_issue(DOMAIN, auth_issue_id(mock_config_entry.entry_id))
    assert issue is not None
    assert issue.translation_key == key
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.usefixtures("disable_sse")
async def test_two_entries_and_reload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test unloading one Vink leaves the other alone."""
    second = make_entry(unique_id="other", data={"url": "http://vink2.example.net"})
    second.add_to_hass(hass)
    mock_standard_endpoints(aioclient_mock, base_url="http://vink2.example.net")
    first = make_entry()
    await setup_entry(hass, aioclient_mock, first)
    assert second.state is first.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(first.entry_id)
    assert second.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_reload(second.entry_id)
