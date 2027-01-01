"""Shared fixtures and mock payloads for Vink tests."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import DOMAIN
from custom_components.vink.startup import async_watch_startup
from homeassistant.components import webhook
from homeassistant.const import CONF_API_KEY, CONF_URL, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant

BASE_URL = "http://vink.example.net:3000"
API = f"{BASE_URL}/api/v1"
API_KEY = "vink_0123456789abcdef0123456789abcdef"
INSTANCE_ID = "11111111-1111-4111-8111-111111111111"
PLEJE_URL = "http://pleje.example.net:3000"
PLEJE_KEY = "pleje_0123456789abcdef0123456789abcdef"
HA_URL = "http://ha.example.net:8123"
WEBHOOK_ID = "0123456789abcdef" * 4
PHONE = "notify.phone_anna"

INFO_PAYLOAD: dict[str, Any] = {
    "app": "vink",
    "version": "0.2.0",
    "instanz_id": INSTANCE_ID,
    "haushalt_name": "Musterhaus",
    "link": "https://vink.example.net",
    "ha_pfad": None,
    "bereich": "haushalt",
    "funktionen": {
        "alertmanager": False,
        "regeln": False,
        "messwerte": False,
        "web_push": True,
        "ersatzweg": False,
        "oidc": False,
        "pleje": False,
        "home_assistant": False,
    },
}


def features(**changes: bool) -> dict[str, Any]:
    """Return the info payload with other features."""
    return {**INFO_PAYLOAD, "funktionen": {**INFO_PAYLOAD["funktionen"], **changes}}


def alarm(alarm_id: int, title: str, severity: str = "warning", **changes: Any) -> dict[str, Any]:
    """Return an alarm payload."""
    name = title.title().replace(" ", "")
    return {
        "id": alarm_id,
        "name": name,
        "titel": title,
        "text": "",
        "schwere": severity,
        "zustand": "feuert",
        "stumm": False,
        "beginn": "2026-12-19T00:13:28.000Z",
        "ende": None,
        "labels": {"alertname": name, "severity": severity},
        "von_dir": False,
        "link": f"https://vink.example.net/alarm/{alarm_id}",
        "pfad": f"/alarm/{alarm_id}",
        **changes,
    }


ALARM_WATER = alarm(31, "Wasser erkannt", "critical", text="Melder Keller", von_dir=True)
ALARM_BATTERY = alarm(23, "Batterien schwach", text="Bewegungsmelder Flur 1 %")
ALARM_BACKUP = alarm(7, "Backup fehlt", "warning", stumm=True, text="Server")


def alarms_payload(*alarms: dict[str, Any]) -> dict[str, Any]:
    """Return the answer of GET /alarme for these alarms."""
    loud = [item["schwere"] for item in alarms if not item["stumm"]]
    return {
        "jetzt": "2026-12-22T01:00:00.000Z",
        "zahlen": {
            "gilt": True,
            "stand_um": "2026-12-22T01:00:00.000Z",
            "alle": len(alarms),
            "laut": len(loud),
            "kritisch": loud.count("critical"),
            "warnung": loud.count("warning"),
            "info": loud.count("info"),
            "stumm": len(alarms) - len(loud),
        },
        "alarme": list(alarms),
    }


ALARMS_PAYLOAD = alarms_payload(ALARM_WATER, ALARM_BATTERY, ALARM_BACKUP)

SILENCE: dict[str, Any] = {
    "id": "22222222-2222-4222-8222-222222222222",
    "titel": "Backup fehlt",
    "von": "2026-12-22T00:00:00.000Z",
    "bis": "2026-12-23T00:00:00.000Z",
    "geplant": False,
    "wartung": False,
    "wer": "Anna",
}
SILENCES_PAYLOAD: dict[str, Any] = {"wartung": None, "stumm": [SILENCE]}


def maintenance_payload(until: str, **changes: Any) -> dict[str, Any]:
    """Return the answer of GET /stumm while a maintenance is on."""
    maintenance = {"bis": until, "anlass": "Umbau", "auch_kritisches": False, **changes}
    return {"wartung": maintenance, "stumm": [SILENCE]}


@pytest.fixture(autouse=True)
async def berlin_time_zone(hass: HomeAssistant) -> None:
    """Use a time zone that differs from UTC, so mixing them up is noticed."""
    await hass.config.async_set_time_zone("Europe/Berlin")


@pytest.fixture(autouse=True)
def storage(hass_storage: dict[str, Any]) -> dict[str, Any]:
    """Keep the storage in memory."""
    return hass_storage


@pytest.fixture(autouse=True)
def no_deprecated_calls(caplog: pytest.LogCaptureFixture) -> Generator[None]:
    """Fail if Home Assistant complains about how the integration uses it."""
    yield
    for phase in ("setup", "call"):
        complaints = [
            record.getMessage()
            for record in caplog.get_records(phase)
            if "Detected that custom integration" in record.getMessage()
        ]
        assert not complaints


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Create a standard Vink MockConfigEntry."""
    return make_entry()


def make_entry(**changes: Any) -> MockConfigEntry:
    """Create a Vink MockConfigEntry with changed arguments."""
    data = {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY, **changes.pop("data", {})}
    return MockConfigEntry(
        **{
            "domain": DOMAIN,
            "title": "Vink (Musterhaus)",
            "unique_id": INSTANCE_ID,
            "data": data,
            **changes,
        }
    )


@pytest.fixture
def disable_sse() -> Generator[None]:
    """Prevent background SSE task from starting during non-SSE tests."""
    with patch("custom_components.vink.coordinator.VinkCoordinator.async_start_sse"):
        yield


def mock_standard_endpoints(
    aioclient_mock: AiohttpClientMocker,
    *,
    base_url: str = BASE_URL,
    **payloads: Any,
) -> None:
    """Register standard Vink endpoints on aioclient_mock."""
    defaults = {"info": INFO_PAYLOAD, "alarme": ALARMS_PAYLOAD, "stumm": SILENCES_PAYLOAD}
    for path, payload in {**defaults, **payloads}.items():
        aioclient_mock.get(f"{base_url}/api/v1/{path}", json=payload)
    aioclient_mock.put(f"{base_url}/api/v1/alarme", json={"feuernd": 0, "neu": 0, "behoben": 0})


async def setup_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    **payloads: Any,
) -> None:
    """Set up an entry against mocked endpoints."""
    entry.add_to_hass(hass)
    mock_standard_endpoints(aioclient_mock, **payloads)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def requests(aioclient_mock: AiohttpClientMocker, method: str, path: str) -> list[Any]:
    """Return the JSON bodies of all requests to a path."""
    return [
        body
        for called_method, url, body, _headers in aioclient_mock.mock_calls
        if called_method == method and url.path == f"/api/v1{path}"
    ]


async def restart(
    hass: HomeAssistant, entry: MockConfigEntry, *, started: bool = True
) -> MockConfigEntry:
    """Do what a restart does to the integration: everything but the storage is new."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.set_state(CoreState.not_running)
    async_watch_startup(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if started:
        await finish_start(hass)
    return entry


async def finish_start(hass: HomeAssistant) -> None:
    """Let Home Assistant finish its start."""
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done(wait_background_tasks=True)


def is_listening(hass: HomeAssistant, webhook_id: str) -> bool:
    """Return whether somebody listens to a webhook."""

    async def _handle(_hass: HomeAssistant, _webhook_id: str, _request: Any) -> None:
        """Do nothing."""

    try:
        webhook.async_register(hass, "test", "Test", webhook_id, _handle)
    except ValueError:
        return True
    webhook.async_unregister(hass, webhook_id)
    return False


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta | float
) -> None:
    """Let time pass, and everything happen that is due by then."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
