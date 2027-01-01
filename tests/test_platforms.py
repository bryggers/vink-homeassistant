"""Tests for all Vink entity platforms."""

from datetime import UTC, datetime, timedelta
from typing import Any

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import CONF_MAINTENANCE_MINUTES, DOMAIN, PLATFORMS
from custom_components.vink.models import VinkSseEvent
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import (
    ALARM_BACKUP,
    ALARM_BATTERY,
    ALARM_WATER,
    API,
    BASE_URL,
    INSTANCE_ID,
    SILENCES_PAYLOAD,
    advance,
    alarm,
    alarms_payload,
    features,
    maintenance_payload,
    make_entry,
    mock_standard_endpoints,
    requests,
    setup_entry,
)

ACTIVE = "sensor.vink_musterhaus_active_alarms"
SWITCH = "switch.vink_musterhaus_maintenance"
EVENT = "event.vink_musterhaus_notification"

pytestmark = pytest.mark.usefixtures("disable_sse")


@pytest.fixture(autouse=True)
def frozen_time(freezer: FrozenDateTimeFactory) -> None:
    """Start at a known time."""
    freezer.move_to("2026-12-22T01:00:00+00:00")


def get_state(hass: HomeAssistant, entity_id: str) -> State:
    """Return a state that has to exist."""
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state


async def switch(hass: HomeAssistant, service: str) -> None:
    """Use the maintenance switch."""
    await hass.services.async_call(
        SWITCH_DOMAIN, service, target={ATTR_ENTITY_ID: SWITCH}, blocking=True
    )


def test_sensors_come_first() -> None:
    """Test sensors know the new values when a binary sensor starts an automation."""
    assert PLATFORMS.index(Platform.SENSOR) < PLATFORMS.index(Platform.BINARY_SENSOR)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test numbers, and the alarms behind them without the silenced ones."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    for key, state in (
        ("sensor.vink_musterhaus_active_alarms", "2"),
        ("sensor.vink_musterhaus_critical_alarms", "1"),
        ("sensor.vink_musterhaus_silenced_alarms", "1"),
        ("binary_sensor.vink_musterhaus_alarm", STATE_ON),
        ("binary_sensor.vink_musterhaus_critical_alarm", STATE_ON),
        ("binary_sensor.vink_musterhaus_live_connection", STATE_OFF),
    ):
        assert get_state(hass, key).state == state, key
    assert get_state(hass, ACTIVE).attributes["alarms"] == [
        {
            "title": "Wasser erkannt",
            "text": "Melder Keller",
            "severity": "critical",
            "since": "2026-12-19T00:13:28.000Z",
            "link": "https://vink.example.net/alarm/31",
        },
        {
            "title": "Batterien schwach",
            "text": "Bewegungsmelder Flur 1 %",
            "severity": "warning",
            "since": "2026-12-19T00:13:28.000Z",
            "link": "https://vink.example.net/alarm/23",
        },
    ]
    assert "alarms" not in get_state(hass, "sensor.vink_musterhaus_critical_alarms").attributes


async def test_attributes_are_not_recorded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test the database does not fill up with texts Vink has anyway."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    info = get_state(hass, ACTIVE).state_info
    assert info is not None
    assert "alarms" in info["unrecorded_attributes"]


@pytest.mark.parametrize(
    ("alarms", "loud", "critical"),
    [
        ([], STATE_OFF, STATE_OFF),
        ([ALARM_BACKUP], STATE_ON, STATE_OFF),
        ([{**ALARM_WATER, "stumm": True}], STATE_ON, STATE_ON),
        ([ALARM_BATTERY], STATE_ON, STATE_OFF),
        ([ALARM_WATER], STATE_ON, STATE_ON),
    ],
)
async def test_binary_sensors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    alarms: list[dict[str, Any]],
    loud: str,
    critical: str,
) -> None:
    """Test open incidents remain visible even when muted."""
    await setup_entry(hass, aioclient_mock, mock_config_entry, alarme=alarms_payload(*alarms))
    assert get_state(hass, "binary_sensor.vink_musterhaus_alarm").state == loud
    assert get_state(hass, "binary_sensor.vink_musterhaus_critical_alarm").state == critical


async def test_long_lists_and_missing_links(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test ten alarms are enough, and a link is made up if Vink does not know its address."""
    many = [alarm(number, f"Alarm {number}", link=None) for number in range(1, 40)]
    many[1]["pfad"] = None
    await setup_entry(hass, aioclient_mock, mock_config_entry, alarme=alarms_payload(*many))
    state = get_state(hass, ACTIVE)
    assert state.state == "39"
    assert len(state.attributes["alarms"]) == 10
    assert state.attributes["alarms"][0]["link"] == f"{BASE_URL}/alarm/1"
    assert state.attributes["alarms"][1]["link"] is None


async def test_enabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test all entities are enabled by default and their IDs are stable."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    entries = er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    disabled = {entry.unique_id for entry in entries if entry.disabled_by is not None}
    assert not disabled
    assert {
        (entry.domain, entry.unique_id.removeprefix(f"{INSTANCE_ID}_")) for entry in entries
    } == {
        ("binary_sensor", "alarm"),
        ("binary_sensor", "critical_alarm"),
        ("binary_sensor", "sse_connected"),
        ("event", "notification"),
        ("sensor", "active_alarms"),
        ("sensor", "critical_alarms"),
        ("sensor", "silenced_alarms"),
        ("switch", "maintenance"),
        ("sensor", "open_alarms"),
        ("sensor", "warnings"),
        ("sensor", "information"),
        ("sensor", "silenced_critical_alarms"),
        ("sensor", "oldest_open_alarm"),
        ("sensor", "maintenance_until"),
        ("sensor", "next_silence_end"),
        ("sensor", "last_confirmed_status"),
        ("sensor", "pending_reports"),
        ("binary_sensor", "critical_alarm_silenced"),
        ("binary_sensor", "maintenance_includes_critical"),
        ("binary_sensor", "alarm_status_confirmed"),
        ("binary_sensor", "last_report_success"),
        ("binary_sensor", "fallback_configured"),
    }


async def test_unavailable_without_vink(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test entities say so when Vink is gone, and come back."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    entity_ids = [ACTIVE, SWITCH, EVENT, "binary_sensor.vink_musterhaus_alarm"]

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/alarme", exc=aiohttp.ClientError("down"))
    mock_standard_endpoints(aioclient_mock)
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    assert {get_state(hass, entity_id).state for entity_id in entity_ids} == {STATE_UNAVAILABLE}

    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock)
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    assert STATE_UNAVAILABLE not in {get_state(hass, entity_id).state for entity_id in entity_ids}


@pytest.mark.parametrize(
    ("payload", "event_type"),
    [
        ({"art": "alarm", "schwere": "critical"}, "critical"),
        ({"art": "alarm", "schwere": "warning"}, "warning"),
        ({"art": "alarm", "schwere": "info"}, "info"),
        ({"art": "entwarnung", "schwere": "critical"}, "resolved"),
        # Nothing Vink sends is swallowed because this version does not know it
        ({"art": "alarm", "schwere": "fatal"}, "warning"),
        ({}, "warning"),
    ],
)
async def test_event_entity(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    payload: dict[str, Any],
    event_type: str,
) -> None:
    """Test each notification has a type to trigger on."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    assert get_state(hass, EVENT).state == STATE_UNKNOWN
    data = {**payload, "titel": "Wasser erkannt"}
    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator._handle_sse_event(VinkSseEvent("mitteilung", data))
    state = get_state(hass, EVENT)
    assert state.attributes["event_type"] == event_type
    assert "titel" not in state.attributes
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.parametrize(("options", "minutes"), [({}, 60), ({CONF_MAINTENANCE_MINUTES: 15}, 15)])
async def test_maintenance_switch(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    options: dict[str, Any],
    minutes: int,
) -> None:
    """Test turning maintenance on for the usual time, and off early."""
    await setup_entry(hass, aioclient_mock, make_entry(options=options))
    state = get_state(hass, SWITCH)
    assert state.state == STATE_OFF
    assert "until" not in state.attributes

    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{API}/wartung", json={"bis": "2026-12-22T02:00:00.000Z"})
    mock_standard_endpoints(aioclient_mock, stumm=maintenance_payload("2026-12-22T02:00:00.000Z"))
    await switch(hass, SERVICE_TURN_ON)
    assert requests(aioclient_mock, "POST", "/wartung") == [
        {"minuten": minutes, "auch_kritisches": False}
    ]
    state = get_state(hass, SWITCH)
    assert state.state == STATE_ON
    assert state.attributes["until"] == datetime(2026, 12, 22, 2, tzinfo=UTC)
    assert "reason" not in state.attributes
    assert state.attributes["include_critical"] is False

    aioclient_mock.clear_requests()
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": True})
    mock_standard_endpoints(aioclient_mock)
    await switch(hass, SERVICE_TURN_OFF)
    assert len(requests(aioclient_mock, "DELETE", "/wartung")) == 1
    assert get_state(hass, SWITCH).state == STATE_OFF


async def test_maintenance_ends_on_time(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the switch turns off by itself, and what is loud again shows up."""
    # Until just before the next poll, and Vink still names it a moment later
    until = "2026-12-22T01:04:00.000Z"
    quiet = alarms_payload({**ALARM_BATTERY, "stumm": True})
    await setup_entry(
        hass, aioclient_mock, mock_config_entry, stumm=maintenance_payload(until), alarme=quiet
    )
    assert get_state(hass, SWITCH).state == STATE_ON
    assert get_state(hass, ACTIVE).state == "0"
    await advance(hass, freezer, timedelta(minutes=3, seconds=58))
    assert get_state(hass, SWITCH).state == STATE_ON

    aioclient_mock.clear_requests()
    mock_standard_endpoints(
        aioclient_mock, stumm=maintenance_payload(until), alarme=alarms_payload(ALARM_BATTERY)
    )
    await advance(hass, freezer, 2)
    assert get_state(hass, SWITCH).state == STATE_OFF
    assert "until" not in get_state(hass, SWITCH).attributes
    assert get_state(hass, ACTIVE).state == "1"


async def test_extended_maintenance(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the switch waits for the new end, and an unload stops the waiting."""
    first, second = "2026-12-22T01:10:00.000Z", "2026-12-22T01:20:00.000Z"
    await setup_entry(hass, aioclient_mock, mock_config_entry, stumm=maintenance_payload(first))
    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock, stumm=maintenance_payload(second))
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await advance(hass, freezer, timedelta(minutes=11))
    assert get_state(hass, SWITCH).state == STATE_ON
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("answer", "expected", "key"),
    [
        ({"status": 403, "json": {"fehler": "x"}}, HomeAssistantError, "insufficient_scope"),
        ({"status": 401, "json": {"fehler": "x"}}, HomeAssistantError, "invalid_auth"),
        ({"status": 409, "json": {"fehler": "Geht nicht"}}, ServiceValidationError, "api_error"),
        ({"status": 503, "json": {"fehler": "Weg"}}, HomeAssistantError, "api_error"),
        ({"exc": aiohttp.ClientError("down")}, HomeAssistantError, "cannot_connect"),
    ],
)
async def test_switch_reports_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    answer: dict[str, Any],
    expected: type[HomeAssistantError],
    key: str,
) -> None:
    """Test nobody believes that alarms are silent when they are not."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.post(f"{API}/wartung", **answer)
    aioclient_mock.delete(f"{API}/wartung", **answer)
    for service in (SERVICE_TURN_ON, SERVICE_TURN_OFF):
        with pytest.raises(expected) as err:
            await switch(hass, service)
        assert type(err.value) is expected
        assert err.value.translation_key == key
    assert get_state(hass, SWITCH).state == STATE_OFF


async def test_two_instances(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test two households do not get in each other's way."""
    other = {**features(), "instanz_id": "other", "haushalt_name": "Ferienhaus"}
    second = make_entry(unique_id="other", data={"url": "http://vink2.example.net"})
    second.add_to_hass(hass)
    mock_standard_endpoints(
        aioclient_mock,
        base_url="http://vink2.example.net",
        info=other,
        alarme=alarms_payload(),
        stumm=SILENCES_PAYLOAD,
    )
    await setup_entry(hass, aioclient_mock, make_entry())
    assert get_state(hass, ACTIVE).state == "2"
    assert get_state(hass, "sensor.vink_ferienhaus_active_alarms").state == "0"
    assert entity_registry.async_get_entity_id("sensor", DOMAIN, "other_active_alarms") is not None


async def test_silenced_critical_still_open(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Silence stops notifications, it does not fix a leak."""
    await setup_entry(
        hass,
        aioclient_mock,
        mock_config_entry,
        alarme=alarms_payload({**ALARM_WATER, "stumm": True}),
    )
    assert get_state(hass, ACTIVE).state == "0"
    for key in ("alarm", "critical_alarm", "critical_alarm_silenced"):
        assert get_state(hass, f"binary_sensor.vink_musterhaus_{key}").state == STATE_ON
    assert get_state(hass, "sensor.vink_musterhaus_silenced_critical_alarms").state == "1"


async def test_no_all_clear_without_confirmed_counts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """An unconfirmed empty snapshot must not turn off either problem sensor."""
    stale = alarms_payload()
    stale["zahlen"].update(gilt=False, stand_um="2026-12-22T00:15:00Z")
    await setup_entry(hass, aioclient_mock, mock_config_entry, alarme=stale)
    for key in (
        ACTIVE,
        "binary_sensor.vink_musterhaus_alarm",
        "binary_sensor.vink_musterhaus_critical_alarm",
    ):
        assert get_state(hass, key).state == STATE_UNAVAILABLE
    assert (
        get_state(hass, "binary_sensor.vink_musterhaus_alarm_status_confirmed").state == STATE_OFF
    )
    assert (
        get_state(hass, "sensor.vink_musterhaus_last_confirmed_status").state
        == "2026-12-22T00:15:00+00:00"
    )
    assert get_state(hass, SWITCH).state == STATE_OFF
    aioclient_mock.clear_requests()
    fresh = alarms_payload()
    fresh["zahlen"].update(gilt=True, stand_um="2026-12-22T01:00:00Z")
    mock_standard_endpoints(aioclient_mock, alarme=fresh)
    await mock_config_entry.runtime_data.coordinator.async_refresh_alarms()
    assert get_state(hass, ACTIVE).state == "0"
    assert get_state(hass, "binary_sensor.vink_musterhaus_alarm_status_confirmed").state == STATE_ON


async def test_times_and_status(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    alarms = alarms_payload(
        ALARM_BATTERY,
        {**ALARM_BACKUP, "beginn": "2026-12-19T00:15:00+02:00"},
        alarm(12, "Info", "info"),
    )
    silences = maintenance_payload("2026-12-22T01:10:00Z", auch_kritisches=True)
    first = silences["stumm"][0]
    silences["stumm"].extend(
        [
            {**first, "bis": "2026-12-22T01:02:00Z", "wartung": True},
            {**first, "bis": "2026-12-22T01:03:00Z"},
            {**first, "bis": "2026-12-22T01:00:00Z"},
        ]
    )
    await setup_entry(
        hass,
        aioclient_mock,
        make_entry(options={"record_details": True}),
        alarme=alarms,
        stumm=silences,
        info=features(ersatzweg=True),
    )
    for key, value in {
        "open_alarms": "3",
        "information": "1",
        "warnings": "1",
        "oldest_open_alarm": "2026-12-18T22:15:00+00:00",
        "next_silence_ends": "2026-12-22T01:03:00+00:00",
        "maintenance_until": "2026-12-22T01:10:00+00:00",
    }.items():
        assert get_state(hass, "sensor.vink_musterhaus_" + key).state == value, key
    assert get_state(hass, SWITCH).attributes["reason"] == "Umbau"
    for key in ("critical_alarms_muted_during_maintenance", "fallback_configured"):
        assert get_state(hass, "binary_sensor.vink_musterhaus_" + key).state == STATE_ON
    await advance(hass, freezer, 180)
    assert (
        get_state(hass, "sensor.vink_musterhaus_next_silence_ends").state
        == "2026-12-23T00:00:00+00:00"
    )


async def test_event_history_and_bus_without_consent(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    events = async_capture_events(hass, "vink_event")
    event = {
        "art": "alarm",
        "schwere": "critical",
        "feuernd": 1,
        "alarm_ids": [31],
        "name": "Wasser",
        "titel": "Anna",
        "text": "Keller",
        "link": "https://vink.example.net",
        "extra": "privat",
    }
    entry.runtime_data.coordinator._handle_sse_event(VinkSseEvent("mitteilung", event))
    await hass.async_block_till_done()
    for payload in (get_state(hass, EVENT).attributes, events[0].data):
        assert payload["event_type"] == "critical"
        assert payload["alarm_ids"] == [31]
        assert not {"name", "titel", "text", "link", "extra"} & payload.keys()


async def test_revocation_removes_details_and_maintenance_control(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = make_entry(options={"record_details": True})
    await setup_entry(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    coordinator._handle_sse_event(
        VinkSseEvent("mitteilung", {"titel": "Anna", "schwere": "critical"})
    )
    assert get_state(hass, EVENT).attributes["titel"] == "Anna"
    assert get_state(hass, ACTIVE).attributes["alarms"]
    aioclient_mock.clear_requests()
    mock_standard_endpoints(
        aioclient_mock,
        info={**features(), "freigaben": {"melden": True}},
        stumm=maintenance_payload("2026-12-22T04:30:00Z"),
    )
    await coordinator.async_refresh()
    assert "titel" not in get_state(hass, EVENT).attributes
    assert "alarms" not in get_state(hass, ACTIVE).attributes
    assert get_state(hass, SWITCH).state == STATE_UNAVAILABLE
    assert (
        get_state(hass, "sensor.vink_musterhaus_maintenance_until").state
        == "2026-12-22T04:30:00+00:00"
    )
    assert entry.data["permissions"] == {"melden": True}
