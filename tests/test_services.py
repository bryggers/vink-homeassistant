"""Tests for the Vink actions."""

from typing import Any

import aiohttp
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import CONF_MAINTENANCE_MINUTES, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    ALARMS_PAYLOAD,
    API,
    HA_URL,
    INFO_PAYLOAD,
    SILENCES_PAYLOAD,
    make_entry,
    mock_standard_endpoints,
    requests,
    setup_entry,
)

SILENCED = {"id": "uuid", "bis": "2026-12-22T03:00:00.000Z"}
TITLE = "Gefrierschrank zu warm"

pytestmark = pytest.mark.usefixtures("disable_sse")


async def call(hass: HomeAssistant, action: str, **data: Any) -> dict[str, Any]:
    """Call an action and return its response."""
    response = await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=True
    )
    assert response is not None
    return dict(response)


@pytest.fixture
async def entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    disable_sse: None,
) -> MockConfigEntry:
    """Set up Vink and answer every write request."""
    await hass.config.async_update(external_url=HA_URL)
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.mock_calls.clear()
    aioclient_mock.post(f"{API}/stumm", json=SILENCED)
    aioclient_mock.delete(f"{API}/stumm/uuid", json={"id": "uuid", "aufgehoben": True})
    aioclient_mock.post(f"{API}/wartung", json={"bis": "2026-12-22T03:00:00.000Z"})
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": True})
    return mock_config_entry


def reported(entry: MockConfigEntry, alarm_id: str) -> Any:
    """Return an alarm from the list of Home Assistant."""
    alarm = entry.runtime_data.reporter.async_get(alarm_id)
    assert alarm is not None
    return alarm


async def test_report_alarm_with_everything(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Test all details of an alarm arrive where Vink expects them."""
    response = await call(
        hass,
        "report_alarm",
        title=TITLE,
        message="  -9 °C  ",
        severity="critical",
        alarm_id="freezer",
        name="FreezerWarm",
        link=f"{HA_URL}/kitchen",
        entity_id="sensor.freezer",
        expires_hours=12,
    )
    assert response == {"alarm_id": "freezer", "name": "FreezerWarm"}
    alarm = reported(entry, "freezer")
    assert alarm.labels == {
        "alertname": "FreezerWarm",
        "severity": "critical",
        "quelle": "home_assistant",
        "alarm_id": "freezer",
        "entity_id": "sensor.freezer",
    }
    assert alarm.annotations == {
        "summary": TITLE,
        "description": "-9 °C",
        "home_assistant": f"{HA_URL}/config/entities?more-info-entity-id=sensor.freezer",
        "link": f"{HA_URL}/kitchen",
    }
    assert (alarm.expires_at - alarm.starts_at).total_seconds() == 12 * 3600


async def test_report_alarm_made_up_ids(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test alarms without an ID are told apart by title and origin."""
    data = {"title": TITLE, "message": "Zu warm"}
    name = "HaGefrierschrankZuWarm"
    plain = await call(hass, "report_alarm", **data)
    assert plain == {"alarm_id": "hagefrierschrankzuwarm", "name": name}
    # Again is the same alarm, for something else it is another one
    assert await call(hass, "report_alarm", **data) == plain
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "freezer")}, name="Truhe"
    )
    sensor = entity_registry.async_get_or_create("sensor", "test", "x", device_id=device.id)
    by_device = await call(hass, "report_alarm", **data, device_id=device.id)
    by_entity = await call(hass, "report_alarm", **data, entity_id=sensor.entity_id)
    ids = {answer["alarm_id"] for answer in (plain, by_device, by_entity)}
    assert len(ids) == 3
    assert {answer["name"] for answer in (plain, by_device, by_entity)} == {name}
    page = f"{HA_URL}/config/devices/device/{device.id}"
    alarm = reported(entry, by_device["alarm_id"])
    assert alarm.labels["device_id"] == device.id
    assert alarm.annotations["home_assistant"] == page
    alarm = reported(entry, by_entity["alarm_id"])
    assert alarm.labels["entity_id"] == sensor.entity_id
    assert "device_id" not in alarm.labels
    assert alarm.annotations["home_assistant"] == page

    # Two problems must not end up under one title in Vink
    other = await call(hass, "report_alarm", title="Backup fehlt", message="Seit gestern")
    assert other["name"] == "HaBackupFehlt"
    assert reported(entry, other["alarm_id"]).severity == "warning"


async def test_alarm_about_something_that_does_not_exist(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test a typing error in a device does not keep an alarm from people."""
    await call(hass, "report_alarm", title=TITLE, message="x", alarm_id="1", device_id="gone")
    assert reported(entry, "1").labels["device_id"] == "gone"


async def test_resolve_alarm(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Test alarms end by ID or name, and ending nothing is fine."""
    for number in ("1", "2", "3"):
        name = "Eins" if number == "1" else "Andere"
        await call(hass, "report_alarm", title=name, message="x", alarm_id=number, name=name)
    assert await call(hass, "resolve_alarm", alarm_id="1") == {"resolved": 1}
    assert await call(hass, "resolve_alarm", alarm_id="1") == {"resolved": 0}
    assert await call(hass, "resolve_alarm", name="Andere") == {"resolved": 2}
    assert await call(hass, "resolve_alarm", name="Andere") == {"resolved": 0}


@pytest.mark.usefixtures("entry")
async def test_silences(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test silencing an alarm or a kind of alarms, and taking that back."""
    assert await call(hass, "silence_alarm", alarm_id=23) == SILENCED
    await call(hass, "silence_alarm", alarm_id=23, duration={"hours": 8}, scope="all")
    await call(hass, "silence_alarm", name="BatterieSchwach", duration="00:10:01")
    assert requests(aioclient_mock, "POST", "/stumm") == [
        {"alarm_id": 23, "minuten": 60, "umfang": "dieser"},
        {"alarm_id": 23, "minuten": 480, "umfang": "alle"},
        # Never shorter than asked for
        {"name": "BatterieSchwach", "minuten": 11},
    ]
    removed = await call(hass, "remove_silence", silence_id="uuid")
    assert removed == {"id": "uuid", "aufgehoben": True}
    # Each change was followed by a refresh
    assert len(requests(aioclient_mock, "GET", "/alarme")) == 4


async def test_maintenance(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test maintenance for a given time, or else for the one from the options."""
    await setup_entry(hass, aioclient_mock, make_entry(options={CONF_MAINTENANCE_MINUTES: 25}))
    aioclient_mock.post(f"{API}/wartung", json={"bis": "2026-12-22T03:00:00.000Z"})
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": True})
    started = await call(hass, "start_maintenance")
    assert started == {"bis": "2026-12-22T03:00:00.000Z"}
    await call(
        hass, "start_maintenance", duration={"days": 1}, reason="Umbau", include_critical=True
    )
    assert requests(aioclient_mock, "POST", "/wartung") == [
        {"minuten": 25, "auch_kritisches": False},
        {"minuten": 1440, "auch_kritisches": True, "anlass": "Umbau"},
    ]
    assert await call(hass, "end_maintenance") == {"beendet": True}


@pytest.mark.usefixtures("entry")
async def test_get_alarms(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test the response has everything the other actions need."""
    response = await call(hass, "get_alarms")
    assert response["zahlen"] == ALARMS_PAYLOAD["zahlen"]
    assert [alarm["id"] for alarm in response["alarme"]] == [31, 23, 7]
    assert response["stumm"] == SILENCES_PAYLOAD["stumm"]
    assert response["wartung"] is None
    await call(hass, "get_alarms", state="all", days=30)
    queries = [
        dict(request[1].query)
        for request in aioclient_mock.mock_calls
        if request[1].path.endswith("/alarme")
    ]
    assert queries == [{"zustand": "feuert"}, {"zustand": "alle", "tage": "30"}]


@pytest.mark.usefixtures("entry")
@pytest.mark.parametrize(
    ("action", "data", "key"),
    [
        ("resolve_alarm", {}, "alarm_missing"),
        ("silence_alarm", {}, "alarm_missing"),
        ("get_alarms", {"entry_id": "unknown"}, "entry_not_found"),
    ],
)
async def test_calls_that_make_no_sense(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    action: str,
    data: dict[str, Any],
    key: str,
) -> None:
    """Test nothing is guessed."""
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, action, **data)
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key
    assert not aioclient_mock.mock_calls


@pytest.mark.usefixtures("entry")
@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("report_alarm", {"title": "x"}),
        ("report_alarm", {"title": " ", "message": "x"}),
        ("report_alarm", {"title": "x", "message": "x", "severity": "fatal"}),
        ("report_alarm", {"title": "x", "message": "x", "link": "keller"}),
        ("report_alarm", {"title": "x", "message": "x", "expires_hours": 0}),
        (
            "report_alarm",
            {"title": "x", "message": "x", "device_id": "a", "entity_id": "sensor.a"},
        ),
        ("resolve_alarm", {"alarm_id": "1", "name": "x"}),
        ("silence_alarm", {"alarm_id": 1, "duration": {"days": 31}}),
        ("silence_alarm", {"alarm_id": 1, "duration": 0}),
        ("silence_alarm", {"alarm_id": 1, "scope": "dieser"}),
        ("remove_silence", {}),
        ("start_maintenance", {"duration": {"days": 8}}),
        ("get_alarms", {"days": 366}),
    ],
)
async def test_invalid_data(hass: HomeAssistant, action: str, data: dict[str, Any]) -> None:
    """Test Home Assistant itself refuses invalid fields."""
    with pytest.raises(vol.Invalid):
        await call(hass, action, **data)


@pytest.mark.parametrize(
    ("answer", "expected", "key"),
    [
        ({"status": 403, "json": {"fehler": "x"}}, HomeAssistantError, "insufficient_scope"),
        ({"status": 404, "json": {"fehler": "Weg"}}, ServiceValidationError, "api_error"),
        ({"status": 409, "json": {"fehler": "Behoben"}}, ServiceValidationError, "api_error"),
        ({"exc": aiohttp.ClientError("down")}, HomeAssistantError, "cannot_connect"),
    ],
)
async def test_errors_from_vink(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    answer: dict[str, Any],
    expected: type[HomeAssistantError],
    key: str,
) -> None:
    """Test an action reports in its own words why Vink refused it."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.post(f"{API}/stumm", **answer)
    with pytest.raises(expected) as err:
        await call(hass, "silence_alarm", alarm_id=23)
    assert type(err.value) is expected
    assert err.value.translation_key == key


async def test_choosing_the_instance(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test entry_id is only necessary with more than one Vink."""
    first = make_entry()
    second = make_entry(unique_id="other", data={"url": "http://vink2.example.net"})
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    mock_standard_endpoints(aioclient_mock)
    mock_standard_endpoints(aioclient_mock, base_url="http://vink2.example.net")
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    data = {"title": "x", "message": "x"}

    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "report_alarm", **data)
    assert err.value.translation_key == "entry_id_required"
    await call(hass, "report_alarm", **data, entry_id=second.entry_id, alarm_id="1")
    assert first.runtime_data.reporter.async_get("1") is None
    assert reported(second, "1").id == "1"

    assert await hass.config_entries.async_unload(second.entry_id)
    await call(hass, "report_alarm", **data, alarm_id="1")
    assert reported(first, "1").id == "1"
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "report_alarm", **data, entry_id=second.entry_id)
    assert err.value.translation_key == "entry_not_loaded"

    assert await hass.config_entries.async_unload(first.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "report_alarm", **data)
    assert err.value.translation_key == "entry_not_loaded"


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("report_alarm", {"title": "Test", "message": "Küche"}),
        ("resolve_alarm", {"alarm_id": "test"}),
        ("silence_alarm", {"alarm_id": 31}),
        ("remove_silence", {"silence_id": "uuid"}),
        ("start_maintenance", {"include_critical": True}),
        ("get_alarms", {"state": "all"}),
    ],
)
async def test_denied_actions_have_no_side_effects(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    service: str,
    data: dict[str, Any],
) -> None:
    entry = make_entry()
    await setup_entry(
        hass, aioclient_mock, entry, info={**INFO_PAYLOAD, "freigaben": {"wartung": True}}
    )
    aioclient_mock.mock_calls.clear()
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, service, **data)
    assert err.value.translation_key == "insufficient_scope"
    assert entry.runtime_data.reporter.pending_count == 0
    assert not aioclient_mock.mock_calls
