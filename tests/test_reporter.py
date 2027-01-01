"""Tests for how alarms of Home Assistant get to Vink, or to a phone without it."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.vink.const import (
    CONF_BATTERIES,
    CONF_NOTIFY_ENTITIES,
    CONF_REPAIRS,
    CONF_SENSORS,
    DOMAIN,
)
from custom_components.vink.repairs import auth_issue_id
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CoreState, HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .conftest import (
    ALARMS_PAYLOAD,
    API,
    INFO_PAYLOAD,
    PHONE,
    advance,
    alarms_payload,
    finish_start,
    make_entry,
    mock_standard_endpoints,
    requests,
    restart,
    setup_entry,
)

SENSOR = "binary_sensor.water_cellar"
OTHER_PHONE = "notify.tablet"

pytestmark = pytest.mark.usefixtures("disable_sse")


@pytest.fixture(autouse=True)
def frozen_time(freezer: FrozenDateTimeFactory) -> None:
    """Start at a known time, which only passes when a test says so."""
    freezer.move_to("2026-12-22T01:00:00+00:00")


@pytest.fixture
def phones(hass: HomeAssistant) -> list[ServiceCall]:
    """Return what is sent to the phones."""
    for entity_id in (PHONE, OTHER_PHONE):
        hass.states.async_set(entity_id, STATE_UNKNOWN)
    calls: list[ServiceCall] = async_mock_service(hass, "notify", "send_message")
    return calls


def set_sensor(hass: HomeAssistant, state: str, entity_id: str = SENSOR) -> None:
    """Set the state of a water sensor."""
    attributes = {ATTR_DEVICE_CLASS: "moisture", ATTR_FRIENDLY_NAME: "Melder Keller"}
    hass.states.async_set(entity_id, state, attributes)


def sent(aioclient_mock: AiohttpClientMocker) -> list[list[str]]:
    """Return the descriptions of the alarms in every report so far."""
    return [
        [item["annotations"]["description"] for item in body["alarme"]]
        for body in requests(aioclient_mock, "PUT", "/alarme")
    ]


def reject(aioclient_mock: AiohttpClientMocker, **answer: Any) -> None:
    """Let Vink take no more alarms, by default because it does not answer."""
    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{API}/alarme", **(answer or {"exc": aiohttp.ClientError("down")}))
    mock_standard_endpoints(aioclient_mock)


def accept(aioclient_mock: AiohttpClientMocker) -> None:
    """Let Vink take alarms again."""
    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock)


async def report(hass: HomeAssistant, message: str = "Tür steht offen", **data: Any) -> None:
    """Report an alarm through the action."""
    await hass.services.async_call(
        DOMAIN,
        "report_alarm",
        {"title": "Gefrierschrank zu warm", "message": message, **data},
        blocking=True,
    )


async def test_list_is_sent_after_the_start_and_regularly(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Vink gets the complete list, even an empty one, every five minutes."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    assert sent(aioclient_mock) == []
    await advance(hass, freezer, 2)
    assert requests(aioclient_mock, "PUT", "/alarme") == [{"alarme": []}]
    await advance(hass, freezer, timedelta(minutes=5))
    assert sent(aioclient_mock) == [[], []]

    await report(hass)
    await advance(hass, freezer, 2)
    await advance(hass, freezer, timedelta(minutes=5))
    assert sent(aioclient_mock) == [[], [], ["Tür steht offen"], ["Tür steht offen"]]


async def test_report_update_and_resolve(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the life of an alarm that an automation reports."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    await report(hass, severity="critical")
    await advance(hass, freezer, 2)
    [alarm] = requests(aioclient_mock, "PUT", "/alarme")[-1]["alarme"]
    assert alarm == {
        "labels": {
            "alertname": "HaGefrierschrankZuWarm",
            "severity": "critical",
            "quelle": "home_assistant",
            "alarm_id": "hagefrierschrankzuwarm",
        },
        "annotations": {
            "summary": "Gefrierschrank zu warm",
            "description": "Tür steht offen",
        },
        "startsAt": "2026-12-22T01:00:00.000Z",
    }

    # Reported again it is the same alarm, with its beginning
    await report(hass, "Schon bei -5 °C", severity="critical")
    await advance(hass, freezer, 2)
    [updated] = requests(aioclient_mock, "PUT", "/alarme")[-1]["alarme"]
    assert updated["labels"] == alarm["labels"]
    assert updated["annotations"]["description"] == "Schon bei -5 °C"
    assert updated["startsAt"] == alarm["startsAt"]

    resolved = await hass.services.async_call(
        DOMAIN,
        "resolve_alarm",
        {"name": "HaGefrierschrankZuWarm"},
        blocking=True,
        return_response=True,
    )
    assert resolved == {"resolved": 1}
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == []


async def test_changes_are_sent_together(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Test a flickering sensor and a burst of alarms lead to one report."""
    set_sensor(hass, STATE_OFF)
    await setup_entry(hass, aioclient_mock, make_entry(options={CONF_SENSORS: [SENSOR]}))
    await advance(hass, freezer, 2)
    aioclient_mock.mock_calls.clear()

    for state in (STATE_ON, STATE_OFF, STATE_ON, STATE_OFF):
        set_sensor(hass, state)
        await advance(hass, freezer, 0.3)
    await report(hass, "Eins", alarm_id="1")
    await report(hass, "Zwei", alarm_id="2")
    assert sent(aioclient_mock) == []
    await advance(hass, freezer, 1)
    assert sent(aioclient_mock) == [["Eins", "Zwei"]]
    await advance(hass, freezer, 60)
    assert len(sent(aioclient_mock)) == 1


async def test_restart_changes_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Test nothing is sent until states can be trusted, and unknown ones end nothing."""
    set_sensor(hass, STATE_ON)
    entry = make_entry(options={CONF_SENSORS: [SENSOR]})
    await setup_entry(hass, aioclient_mock, entry)
    await report(hass)
    await advance(hass, freezer, 2)
    before = requests(aioclient_mock, "PUT", "/alarme")[-1]
    assert len(before["alarme"]) == 2

    # The sensor is gone, comes back without a value, and is off for a moment
    hass.states.async_remove(SENSOR)
    aioclient_mock.mock_calls.clear()
    await restart(hass, entry, started=False)
    set_sensor(hass, STATE_UNAVAILABLE)
    await advance(hass, freezer, timedelta(minutes=10))
    assert sent(aioclient_mock) == []

    await finish_start(hass)
    set_sensor(hass, STATE_OFF)
    await advance(hass, freezer, timedelta(minutes=2, seconds=50))
    set_sensor(hass, STATE_UNKNOWN)
    assert sent(aioclient_mock) == []

    await advance(hass, freezer, 10)
    await advance(hass, freezer, 2)
    assert requests(aioclient_mock, "PUT", "/alarme") == [before]

    # Now the sensor says that it is over
    set_sensor(hass, STATE_OFF)
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Tür steht offen"]


async def test_restart_ends_what_is_over(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Test an alarm that ended while Home Assistant was down is resolved, once."""
    set_sensor(hass, STATE_ON)
    entry = make_entry(options={CONF_SENSORS: [SENSOR]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == [["Melder Keller"]]

    set_sensor(hass, STATE_OFF)
    aioclient_mock.mock_calls.clear()
    await restart(hass, entry)
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == [[]]


async def test_damaged_storage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    storage: dict[str, Any],
) -> None:
    """Test one broken alarm neither affects the others nor keeps Vink from loading."""
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    await report(hass, "Heil", alarm_id="1")
    await report(hass, "Kaputt", alarm_id="2")
    assert await hass.config_entries.async_unload(entry.entry_id)
    del storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["alarms"][1]["starts_at"]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == [["Heil"]]


async def test_alarm_during_the_start_waits(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Test an action during the start is not lost, but sent once it is over."""
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    aioclient_mock.mock_calls.clear()
    await restart(hass, entry)
    await report(hass)
    await advance(hass, freezer, timedelta(minutes=2))
    assert sent(aioclient_mock) == []
    await advance(hass, freezer, timedelta(minutes=1))
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == [["Tür steht offen"]]


async def test_reload_does_not_wait(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Test a reload keeps all alarms, resolves nothing, and goes on right away."""
    set_sensor(hass, STATE_ON)
    entry = make_entry(options={CONF_SENSORS: [SENSOR]})
    await setup_entry(hass, aioclient_mock, entry)
    await report(hass)
    await advance(hass, freezer, 2)
    before = requests(aioclient_mock, "PUT", "/alarme")[-1]
    aioclient_mock.mock_calls.clear()

    set_sensor(hass, STATE_UNAVAILABLE)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await advance(hass, freezer, 2)
    assert requests(aioclient_mock, "PUT", "/alarme") == [before]
    assert not requests(aioclient_mock, "DELETE", "/verbund/home_assistant")


async def test_turned_off_sources_leave_nothing_behind(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """Test alarms end when nobody looks after what caused them anymore."""
    set_sensor(hass, STATE_ON)
    set_sensor(hass, STATE_ON, "binary_sensor.water_attic")
    entry = make_entry(options={CONF_SENSORS: [SENSOR, "binary_sensor.water_attic"]})
    await setup_entry(hass, aioclient_mock, entry)
    await report(hass)
    await advance(hass, freezer, 2)
    assert len(sent(aioclient_mock)[-1]) == 3

    for sensors, left in (([SENSOR], 2), ([], 1)):
        hass.config_entries.async_update_entry(entry, options={CONF_SENSORS: sensors})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await advance(hass, freezer, 2)
        assert len(sent(aioclient_mock)[-1]) == left


async def test_expiry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an alarm ends on its own after the given time, also across a restart."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    await report(hass, "Kurz", alarm_id="kurz", expires_hours=1)
    await report(hass, "Lang", alarm_id="lang", expires_hours="2.5")
    await report(hass, "Immer", alarm_id="immer")
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Kurz", "Lang", "Immer"]

    await advance(hass, freezer, timedelta(minutes=58))
    # Reported again, it starts over
    await report(hass, "Lang", alarm_id="lang", expires_hours=2.5)
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Lang", "Immer"]

    aioclient_mock.mock_calls.clear()
    freezer.tick(timedelta(hours=1))
    await restart(hass, mock_config_entry)
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Lang", "Immer"]

    freezer.tick(timedelta(hours=3))
    await restart(hass, mock_config_entry)
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Immer"]


async def test_unreachable_vink_and_the_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test urgent alarms go to the phones exactly once, and to Vink when it is back."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE, OTHER_PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)

    await report(hass, "Tür offen", alarm_id="1", severity="critical")
    await report(hass, "Tür offen", alarm_id="2")
    await report(hass, "Filter voll", alarm_id="3", severity="info", title="Filter")
    await advance(hass, freezer, 2)
    # It is tried again before anybody is bothered
    await advance(hass, freezer, 30)
    assert len(sent(aioclient_mock)) == 2
    await advance(hass, freezer, 27)
    assert phones == []

    await advance(hass, freezer, 1)
    assert [call.data for call in phones] == [
        {
            ATTR_ENTITY_ID: entity_id,
            "title": "Gefrierschrank zu warm",
            "message": "Tür offen",
        }
        for entity_id in (PHONE, OTHER_PHONE)
    ]
    assert len(sent(aioclient_mock)) == 3

    # Neither time, nor a restart, nor an update makes the phones ring again
    await report(hass, "Tür noch offen", alarm_id="1", severity="critical")
    await advance(hass, freezer, timedelta(minutes=20))
    await restart(hass, entry)
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, timedelta(minutes=5))
    assert len(phones) == 2
    assert "Filter" not in str([call.data for call in phones])

    accept(aioclient_mock)
    await advance(hass, freezer, timedelta(minutes=5))
    assert sent(aioclient_mock)[-1] == ["Tür noch offen", "Tür offen", "Filter voll"]
    await advance(hass, freezer, timedelta(minutes=10))
    assert len(phones) == 2
    # The log says it once per start, not with every attempt
    assert caplog.text.count("Vink does not take the alarms of Home Assistant") == 2
    assert caplog.text.count("Vink takes the alarms of Home Assistant again") == 1


async def test_alarm_ends_before_vink_is_back(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test the phones hear that an alarm is over, if Vink has never known about it."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)

    for alarm_id, message in (("1", "Tür offen"), ("2", "Strom weg")):
        await report(hass, message, alarm_id=alarm_id, name="Gefrierschrank")
    await report(hass, "Filter voll", alarm_id="3", name="Filter", severity="info")
    await report(hass, "Rauch", alarm_id="4", name="Rauch", severity="critical")
    await advance(hass, freezer, 60)
    assert len(phones) == 2
    phones.clear()

    # Alarms of a kind come together, and nothing about one the phones do not know
    for name in ("Gefrierschrank", "Filter"):
        await hass.services.async_call(DOMAIN, "resolve_alarm", {"name": name}, blocking=True)
    await hass.async_block_till_done()
    assert [(call.data["title"], call.data["message"]) for call in phones] == [
        ("Resolved: Gefrierschrank zu warm", "Tür offen\nStrom weg")
    ]
    phones.clear()

    # It is not forgotten with a restart
    await restart(hass, entry)
    await advance(hass, freezer, timedelta(minutes=3))
    await hass.services.async_call(DOMAIN, "resolve_alarm", {"alarm_id": "4"}, blocking=True)
    await hass.async_block_till_done()
    assert [call.data["message"] for call in phones] == ["Rauch"]
    phones.clear()

    # Once Vink knows an alarm, Vink says when it is over
    await report(hass, "Wieder offen", alarm_id="5")
    await advance(hass, freezer, 60)
    accept(aioclient_mock)
    await advance(hass, freezer, timedelta(minutes=5))
    assert sent(aioclient_mock)[-1] == ["Wieder offen"]
    phones.clear()
    await hass.services.async_call(DOMAIN, "resolve_alarm", {"alarm_id": "5"}, blocking=True)
    await advance(hass, freezer, 60)
    assert phones == []


async def test_phones_hear_the_end_after_a_change(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test an alarm that gets worse or harmless does not stay on the phones forever."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    for alarm_id in ("1", "2"):
        await report(hass, alarm_id, alarm_id=alarm_id, name=alarm_id, title=alarm_id)
    await advance(hass, freezer, 60)
    phones.clear()

    # Worse, but over before the phones ring again
    await report(hass, "1", alarm_id="1", name="1", title="1", severity="critical")
    await advance(hass, freezer, 30)
    # An info is not worth a notification, so this is the end for a phone
    await report(hass, "2", alarm_id="2", name="2", title="2", severity="info")
    await hass.services.async_call(DOMAIN, "resolve_alarm", {"alarm_id": "1"}, blocking=True)
    await advance(hass, freezer, 60)
    assert sorted(call.data["title"] for call in phones) == ["Resolved: 1", "Resolved: 2"]


async def test_phones_that_do_not_take_the_end(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test it is tried again until a phone knows that an alarm is over."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    await report(hass, alarm_id="1")
    await advance(hass, freezer, 60)
    phones.clear()

    hass.states.async_set(PHONE, STATE_UNAVAILABLE)
    await hass.services.async_call(DOMAIN, "resolve_alarm", {"alarm_id": "1"}, blocking=True)
    await hass.async_block_till_done()
    assert phones == []
    hass.states.async_set(PHONE, STATE_UNKNOWN)
    await advance(hass, freezer, timedelta(minutes=5))
    assert [call.data["title"] for call in phones] == ["Resolved: Gefrierschrank zu warm"]
    await advance(hass, freezer, timedelta(minutes=5))
    assert len(phones) == 1


async def test_alarm_ends_while_a_phone_is_told(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the end never comes before the alarm, and not at all without it."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    told: list[str] = []
    works = True

    async def slow_phone(
        _hass: HomeAssistant, _entity_ids: list[str], title: str, message: str
    ) -> bool:
        if not title.startswith("Resolved"):
            # Both end while the phone gets the first one
            for alarm_id in ("1", "2"):
                await hass.services.async_call(
                    DOMAIN, "resolve_alarm", {"alarm_id": alarm_id}, blocking=True
                )
            await asyncio.sleep(0)
        told.append(f"{title}: {message}")
        return works

    with patch("custom_components.vink.reporter.async_notify", slow_phone):
        for alarm_id in ("1", "2"):
            await report(hass, alarm_id, alarm_id=alarm_id, name=alarm_id)
        await advance(hass, freezer, 60)
        assert told == ["Gefrierschrank zu warm: 1", "Resolved: Gefrierschrank zu warm: 1"]

        told.clear()
        works = False
        await report(hass, "1", alarm_id="1", name="1")
        await advance(hass, freezer, 60)
        assert told == ["Gefrierschrank zu warm: 1"]


@pytest.mark.parametrize(
    ("options", "severity"),
    [({}, "critical"), ({CONF_NOTIFY_ENTITIES: [PHONE]}, "info")],
)
async def test_fallback_needs_a_phone_and_an_urgent_alarm(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
    options: dict[str, Any],
    severity: str,
) -> None:
    """Test nobody is bothered without having asked for it, or for an info."""
    await setup_entry(hass, aioclient_mock, make_entry(options=options))
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    await report(hass, severity=severity)
    for _ in range(6):
        await advance(hass, freezer, 30)
    assert phones == []


async def test_fallback_is_not_needed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test the phones stay quiet if the alarm ends or Vink comes back in time."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    await report(hass, alarm_id="kurz")
    await advance(hass, freezer, 40)
    await hass.services.async_call(DOMAIN, "resolve_alarm", {"alarm_id": "kurz"}, blocking=True)
    await advance(hass, freezer, 60)
    assert phones == []

    # Back just before the minute is over, too late for the last regular attempt
    await report(hass, alarm_id="lang")
    await advance(hass, freezer, 2)
    await advance(hass, freezer, 30)
    accept(aioclient_mock)
    assert sent(aioclient_mock) == []
    await advance(hass, freezer, 28)
    assert sent(aioclient_mock) == [["Tür steht offen"]]
    assert phones == []


async def test_new_alarm_during_an_outage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test each alarm has its own minute, and one that gets worse is a new one."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    await report(hass, "Eins", alarm_id="1")
    await advance(hass, freezer, 30)
    await report(hass, "Zwei", alarm_id="2")
    await advance(hass, freezer, 30)
    assert [call.data["message"] for call in phones] == ["Eins"]
    await advance(hass, freezer, 30)
    assert [call.data["message"] for call in phones] == ["Eins", "Zwei"]

    await report(hass, "Eins", alarm_id="1", severity="critical")
    await advance(hass, freezer, 60)
    assert [call.data["message"] for call in phones] == ["Eins", "Zwei", "Eins"]


async def test_restart_before_the_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test an alarm nobody knows about yet is not forgotten with a restart."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await report(hass, "Alt", alarm_id="1")
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    await report(hass, "Neu", alarm_id="2")
    await advance(hass, freezer, 30)
    await restart(hass, entry)
    await advance(hass, freezer, timedelta(minutes=3))
    # Vink gets the usual minute to answer
    await advance(hass, freezer, 59)
    assert phones == []
    await advance(hass, freezer, 1)
    assert [call.data["message"] for call in phones] == ["Neu"]


async def test_phones_that_do_not_take_a_notification(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test one phone is enough, and without any it is tried again."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE, OTHER_PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)

    hass.states.async_set(PHONE, STATE_UNAVAILABLE)
    hass.states.async_remove(OTHER_PHONE)
    await report(hass)
    await advance(hass, freezer, 60)
    assert phones == []
    assert f"{PHONE} cannot take a notification right now" in caplog.text

    hass.states.async_set(OTHER_PHONE, STATE_UNKNOWN)
    await advance(hass, freezer, 60)
    assert [call.data[ATTR_ENTITY_ID] for call in phones] == [OTHER_PHONE]
    await advance(hass, freezer, timedelta(minutes=10))
    assert len(phones) == 1


async def test_interruption(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the list is sent again as soon as Vink is back, without a change."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator
    await advance(hass, freezer, 2)
    aioclient_mock.mock_calls.clear()

    coordinator._set_sse_state(True)
    await advance(hass, freezer, 2)
    assert len(sent(aioclient_mock)) == 1
    coordinator._set_sse_state(False)
    await advance(hass, freezer, 2)
    assert len(sent(aioclient_mock)) == 1
    coordinator._set_sse_state(True)
    await advance(hass, freezer, 2)
    assert len(sent(aioclient_mock)) == 2

    # The same without a live connection
    coordinator._set_sse_state(False)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/info", exc=aiohttp.ClientError("down"))
    mock_standard_endpoints(aioclient_mock)
    await coordinator.async_refresh()
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == []
    accept(aioclient_mock)
    await coordinator.async_refresh()
    await advance(hass, freezer, 2)
    assert len(sent(aioclient_mock)) == 1


async def test_rejected_key(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test a rejected key asks for a new one, and alarms still reach a phone."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock, status=401, json={"fehler": "Ungültiger Schlüssel"})
    await report(hass)
    await advance(hass, freezer, 2)
    issue = issue_registry.async_get_issue(DOMAIN, auth_issue_id(entry.entry_id))
    assert issue is not None
    assert issue.translation_key == "auth_failed"
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH

    # Trying again soon would not help, but the alarm must not get lost
    await advance(hass, freezer, 40)
    assert len(sent(aioclient_mock)) == 1
    await advance(hass, freezer, 18)
    assert len(phones) == 1


async def test_refused_list_is_not_repeated_right_away(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a list Vink does not understand is only sent with the regular ones."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock, status=400, json={"fehler": "Alarm 1 ist kein Objekt."})
    await report(hass)
    await advance(hass, freezer, 2)
    await advance(hass, freezer, 60)
    assert len(sent(aioclient_mock)) == 1
    assert "Alarm 1 ist kein Objekt." in caplog.text


async def test_only_the_worst_alarms_fit(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test a flood of alarms does not keep the important ones from Vink."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    with patch("custom_components.vink.reporter.MAX_REPORTED_ALARMS", 2):
        for number, severity in enumerate(("info", "warning", "critical", "warning")):
            await report(hass, str(number), alarm_id=str(number), severity=severity)
            freezer.tick(0.1)
        await advance(hass, freezer, 2)
        assert sent(aioclient_mock)[-1] == ["2", "1"]
        assert entry.runtime_data.reporter.pending_count == 2
        assert not entry.runtime_data.reporter.up_to_date
        # Vink does not know the last warning, so the phone has to
        await advance(hass, freezer, 60)
    assert [call.data["message"] for call in phones] == ["3"]


async def test_refresh_without_live_connection(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the own alarm shows up in Home Assistant without waiting for a poll."""
    await setup_entry(hass, aioclient_mock, mock_config_entry, alarme=alarms_payload())
    await advance(hass, freezer, 2)
    state = hass.states.get("sensor.vink_musterhaus_active_alarms")
    assert state is not None
    assert state.state == "0"

    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{API}/alarme", json={"feuernd": 1, "neu": 1, "behoben": 0})
    mock_standard_endpoints(aioclient_mock)
    await report(hass)
    await advance(hass, freezer, 2)
    state = hass.states.get("sensor.vink_musterhaus_active_alarms")
    assert state is not None
    assert state.state == "2"


async def test_successful_report_ends_an_outage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entities come back as soon as Vink takes alarms again."""
    mock_config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{API}/info", status=401, json={"fehler": "Nein"})
    mock_standard_endpoints(aioclient_mock)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = mock_config_entry.runtime_data.coordinator
    assert coordinator.last_update_success is False

    accept(aioclient_mock)
    await advance(hass, freezer, 2)
    assert coordinator.last_update_success is True
    assert coordinator.data.alarms.to_dict() == ALARMS_PAYLOAD


async def test_nothing_happens_while_home_assistant_stops(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    phones: list[ServiceCall],
) -> None:
    """Test entities that say goodbye do not resolve anything, and no phone rings."""
    set_sensor(hass, STATE_ON)
    entry = make_entry(options={CONF_SENSORS: [SENSOR], CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    reject(aioclient_mock)
    await report(hass)
    await advance(hass, freezer, 2)
    aioclient_mock.mock_calls.clear()
    hass.set_state(CoreState.stopping)
    set_sensor(hass, STATE_OFF)
    await advance(hass, freezer, timedelta(minutes=5))
    assert sent(aioclient_mock) == []
    assert phones == []
    hass.set_state(CoreState.running)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_renamed_entities_are_followed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new entity IDs do not silently end the watch, also several at once."""
    sensor = entity_registry.async_get_or_create("binary_sensor", "test", "water")
    phone = entity_registry.async_get_or_create("notify", "test", "phone")
    entry = make_entry(
        options={CONF_SENSORS: [sensor.entity_id], CONF_NOTIFY_ENTITIES: [phone.entity_id]}
    )
    await setup_entry(hass, aioclient_mock, entry)
    entity_registry.async_update_entity(sensor.entity_id, name="Keller")
    assert entry.options[CONF_SENSORS] == [sensor.entity_id]

    entity_registry.async_update_entity(sensor.entity_id, new_entity_id="binary_sensor.neu")
    entity_registry.async_update_entity(phone.entity_id, new_entity_id="notify.zwischendurch")
    entity_registry.async_update_entity("notify.zwischendurch", new_entity_id="notify.neu")
    await hass.async_block_till_done()
    assert entry.options == {
        CONF_SENSORS: ["binary_sensor.neu"],
        CONF_NOTIFY_ENTITIES: ["notify.neu"],
    }
    assert entry.state is ConfigEntryState.LOADED
    set_sensor(hass, STATE_ON, "binary_sensor.neu")
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Melder Keller"]


async def test_deleted_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the alarm of a sensor ends with it, but one that is just gone keeps it."""
    sensor = entity_registry.async_get_or_create("binary_sensor", "test", "water")
    other = entity_registry.async_get_or_create("binary_sensor", "test", "quiet")
    set_sensor(hass, STATE_ON, sensor.entity_id)
    entry = make_entry(options={CONF_SENSORS: [sensor.entity_id, other.entity_id]})
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)
    hass.states.async_remove(sensor.entity_id)
    await advance(hass, freezer, 60)
    assert entry.runtime_data.reporter.async_get_statistics()["alarms_by_source"] == {"sensor": 1}

    entity_registry.async_remove(other.entity_id)
    entity_registry.async_remove(sensor.entity_id)
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == []
    # Should it come back, it is watched again
    set_sensor(hass, STATE_ON, sensor.entity_id)
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Melder Keller"]


async def test_renamed_entity_during_the_start(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a sensor is followed before anybody looks at it."""
    sensor = entity_registry.async_get_or_create("binary_sensor", "test", "water")
    entry = make_entry(options={CONF_SENSORS: [sensor.entity_id]})
    await setup_entry(hass, aioclient_mock, entry)
    await restart(hass, entry)
    entity_registry.async_update_entity(sensor.entity_id, new_entity_id="binary_sensor.neu")
    assert entry.options == {CONF_SENSORS: ["binary_sensor.neu"]}
    set_sensor(hass, STATE_ON, "binary_sensor.neu")
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock)[-1] == ["Melder Keller"]


async def test_missing_entities_are_named(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    phones: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a sensor or phone that does not exist anymore is not a silent failure."""
    options = {CONF_SENSORS: [SENSOR], CONF_NOTIFY_ENTITIES: [PHONE, "notify.lost"]}
    await setup_entry(hass, aioclient_mock, make_entry(options=options))
    for entity_id in (SENSOR, "notify.lost"):
        assert f"{entity_id} does not exist" in caplog.text
    assert f"{PHONE} does not exist" not in caplog.text


async def test_broken_source_does_not_stop_the_others(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a mistake in one place keeps its alarms, and does not affect the rest."""
    set_sensor(hass, STATE_ON)
    options = {CONF_SENSORS: [SENSOR], CONF_BATTERIES: True, CONF_REPAIRS: True}
    ir.async_create_issue(
        hass,
        "hue",
        "test",
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="test",
    )
    with patch(
        "custom_components.vink.sources.BatterySource.async_find", side_effect=RuntimeError("boom")
    ):
        await setup_entry(hass, aioclient_mock, make_entry(options=options))
        # The titles of repairs are loaded meanwhile, so they may miss the first report
        await advance(hass, freezer, 2)
        await advance(hass, freezer, 2)
    assert len(sent(aioclient_mock)[-1]) == 2
    assert "Could not look for alarms of the source battery" in caplog.text


@pytest.mark.parametrize("disable", [False, True])
async def test_report_on_its_way_does_not_bring_back_alarms(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    disable: bool,
) -> None:
    """Test the empty list is really the last one, however slow Vink is."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    await advance(hass, freezer, 2)
    order: list[str] = []
    arrived = asyncio.Event()
    slow = asyncio.Event()

    async def _take(method: str, url: Any, data: dict[str, Any]) -> AiohttpClientMockResponse:
        """Take a list the way a busy server does."""
        size = len(data["alarme"])
        order.append(f"{size} arrived")
        if size:
            arrived.set()
            await slow.wait()
        order.append(f"{size} done")
        return AiohttpClientMockResponse(
            method, url, json={"feuernd": size, "neu": 0, "behoben": 0}
        )

    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{API}/alarme", side_effect=_take)
    aioclient_mock.delete(f"{API}/verbund/home_assistant", json={})
    mock_standard_endpoints(aioclient_mock)
    await report(hass)
    freezer.tick(2)
    async_fire_time_changed(hass)
    await arrived.wait()

    config_entries = hass.config_entries
    unloading = hass.async_create_task(
        config_entries.async_set_disabled_by(mock_config_entry.entry_id, ConfigEntryDisabler.USER)
        if disable
        else config_entries.async_remove(mock_config_entry.entry_id)
    )
    for _ in range(20):
        await asyncio.sleep(0)
    assert order == ["1 arrived"]
    slow.set()
    await unloading
    await advance(hass, freezer, timedelta(minutes=5))
    assert order == ["1 arrived", "1 done", "0 arrived", "0 done"]


async def test_vink_that_never_answers_does_not_block_an_unload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    storage: dict[str, Any],
) -> None:
    """Test there is a limit to the waiting, and the alarm is not forgotten."""
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    await advance(hass, freezer, 2)

    async def _never(*_: Any) -> AiohttpClientMockResponse:
        await asyncio.Event().wait()
        raise AssertionError

    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{API}/alarme", side_effect=_never)
    await report(hass)
    freezer.tick(2)
    async_fire_time_changed(hass)
    unloading = hass.async_create_task(hass.config_entries.async_unload(entry.entry_id))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not unloading.done()
    freezer.tick(8.1)
    assert await unloading
    [alarm] = storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["alarms"]
    assert alarm["waiting"] is True


async def test_removing_the_entry_ends_everything(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    storage: dict[str, Any],
) -> None:
    """Test no alarm goes on in Vink that nobody can resolve anymore."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    await report(hass)
    # Let storage flush before the first send schedules a second save.
    await advance(hass, freezer, 1)
    await advance(hass, freezer, 1)
    key = f"{DOMAIN}.{mock_config_entry.entry_id}"
    assert len(storage[key]["data"]["alarms"]) == 1

    aioclient_mock.delete(f"{API}/verbund/home_assistant", json={})
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert sent(aioclient_mock)[-1] == []
    assert len(requests(aioclient_mock, "DELETE", "/verbund/home_assistant")) == 1
    assert key not in storage


async def test_pending_tracks_edits_and_resolutions_during_an_outage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    pending = "sensor.vink_musterhaus_pending_reports"
    success = "binary_sensor.vink_musterhaus_last_transfer_successful"

    def state(entity_id: str) -> str:
        result = hass.states.get(entity_id)
        assert result
        return result.state

    assert state(success) == STATE_UNKNOWN
    await report(hass, alarm_id="a")
    await report(hass, alarm_id="b")
    assert state(pending) == "2"
    await advance(hass, freezer, 2)
    assert state(pending) == "0"
    assert state(success) == STATE_ON
    reject(aioclient_mock)
    await report(hass, "Immer noch offen", alarm_id="a")
    assert state(pending) == "1"
    await hass.services.async_call(DOMAIN, "resolve_alarm", {"alarm_id": "b"}, blocking=True)
    await advance(hass, freezer, 2)
    assert state(pending) == "2"
    assert state(success) == STATE_OFF
    await restart(hass, entry)
    assert state(pending) == "2"
    accept(aioclient_mock)
    await advance(hass, freezer, timedelta(minutes=3))
    await advance(hass, freezer, 2)
    assert state(pending) == "0"
    assert state(success) == STATE_ON


async def test_reporting_revoked_and_restored_without_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    await report(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{API}/alarme", status=403, json={"fehler": "Melden ist aus"})
    mock_standard_endpoints(aioclient_mock, info={**INFO_PAYLOAD, "freigaben": {"melden": False}})
    await advance(hass, freezer, 2)
    assert entry.runtime_data.coordinator.last_update_success
    assert not hass.config_entries.flow.async_progress()
    await advance(hass, freezer, timedelta(minutes=5))
    assert len(sent(aioclient_mock)) == 1
    accept(aioclient_mock)
    await entry.runtime_data.coordinator.async_refresh()
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == [["Tür steht offen"]]


async def test_late_acknowledgement_does_not_clear_newer_changes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry)
    reporter = entry.runtime_data.reporter
    arrived, allow = asyncio.Event(), asyncio.Event()

    async def accept_late(method: str, url: Any, data: dict[str, Any]) -> AiohttpClientMockResponse:
        arrived.set()
        await allow.wait()
        return AiohttpClientMockResponse(method, url, json={"feuernd": 1, "neu": 0, "behoben": 0})

    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{API}/alarme", side_effect=accept_late)
    mock_standard_endpoints(aioclient_mock)
    await report(hass, "Erste Meldung", alarm_id="wasser")
    freezer.tick(2)
    async_fire_time_changed(hass)
    await asyncio.wait_for(arrived.wait(), timeout=3)
    await report(hass, "Anderer Raum", alarm_id="wasser")
    allow.set()
    await hass.async_block_till_done()
    assert reporter.pending_count == 1
    assert not reporter.up_to_date
    await advance(hass, freezer, 2)
    assert sent(aioclient_mock) == [["Erste Meldung"], ["Anderer Raum"]]
    assert reporter.pending_count == 0
    assert reporter.up_to_date
