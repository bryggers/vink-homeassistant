"""Tests for diagnostics, translations, icons, and brand images."""

import json
from pathlib import Path
import re
import struct
from typing import Any

import aiohttp
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import yaml

from custom_components.vink.const import (
    CONF_HOME_ASSISTANT_URL,
    CONF_NOTIFY_ENTITIES,
    CONF_SENSORS,
    DOMAIN,
    EVENT_TYPES,
    SCOPES,
    SEVERITIES,
    STATES,
)
from custom_components.vink.diagnostics import async_get_config_entry_diagnostics
from custom_components.vink.texts import _ENGLISH, _GERMAN
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_custom_components

from .conftest import (
    API,
    API_KEY,
    HA_URL,
    INSTANCE_ID,
    PHONE,
    WEBHOOK_ID,
    make_entry,
    setup_entry,
)

COMPONENT = Path(__file__).parent.parent / "custom_components" / DOMAIN


def load_json(name: str) -> dict[str, Any]:
    """Load a JSON file of the integration."""
    content: dict[str, Any] = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
    return content


def flatten(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Return all texts of a translation file by their path."""
    texts: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            texts |= flatten(value, f"{path}.")
        else:
            texts[path] = value
    return texts


@pytest.mark.usefixtures("disable_sse")
async def test_diagnostics(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test diagnostics contain numbers, but no secrets and no names."""
    entry = make_entry(
        data={CONF_WEBHOOK_ID: WEBHOOK_ID, CONF_HOME_ASSISTANT_URL: HA_URL},
        options={CONF_NOTIFY_ENTITIES: [PHONE], CONF_SENSORS: ["binary_sensor.anna"]},
    )
    await setup_entry(hass, aioclient_mock, entry)
    await hass.services.async_call(
        DOMAIN, "report_alarm", {"title": "Annas Zimmer", "message": "Zu kalt"}, blocking=True
    )
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry"]["data"]["url"] == REDACTED
    assert diagnostics["instance"]["link"] == REDACTED
    assert diagnostics["entry"]["data"]["api_key"] == REDACTED
    assert diagnostics["entry"]["data"][CONF_WEBHOOK_ID] == REDACTED
    assert diagnostics["entry"]["data"][CONF_HOME_ASSISTANT_URL] == REDACTED
    assert diagnostics["entry"]["options"] == {"notify_entities_count": 1, "sensors_count": 1}
    assert diagnostics["instance"]["haushalt_name"] == REDACTED
    assert diagnostics["instance"]["instanz_id"] == INSTANCE_ID
    assert diagnostics["instance"]["bereich"] == "haushalt"
    assert diagnostics["instance"]["funktionen"]["web_push"] is True
    assert diagnostics["coordinator"] == {
        "sse_connected": False,
        "consecutive_failures": 0,
        "last_update_success": True,
        "update_interval_seconds": 300.0,
    }
    assert diagnostics["reporter"] == {
        "running": True,
        "sources": ["sensor"],
        "alarms_by_source": {"action": 1},
        "alarms_by_severity": {"warning": 1},
        "waiting_count": 1,
        "notified_count": 0,
        "last_report_success": None,
        "pending_count": 1,
    }
    assert diagnostics["summary"] == {
        "alarms": {
            "gilt": True,
            "stand_um": "2026-12-22T01:00:00.000Z",
            "alle": 3,
            "laut": 2,
            "kritisch": 1,
            "warnung": 1,
            "info": 0,
            "stumm": 1,
        },
        "alarms_from_home_assistant_count": 1,
        "silences_count": 1,
        "maintenance": False,
    }
    text = json.dumps(diagnostics, ensure_ascii=False)
    for private in (API_KEY, WEBHOOK_ID, HA_URL, "Musterhaus", "nna", "Melder", "Backup"):
        assert private not in text


@pytest.mark.usefixtures("disable_sse")
async def test_diagnostics_without_vink(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test diagnostics help most when nothing works."""
    mock_config_entry.add_to_hass(hass)
    for path in ("info", "alarme", "stumm"):
        aioclient_mock.get(f"{API}/{path}", exc=aiohttp.ClientError("down"))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert diagnostics["coordinator"]["consecutive_failures"] == 1
    assert "summary" not in diagnostics


def test_translations_are_complete() -> None:
    """Test both languages have the same texts with the same placeholders."""
    assert load_json("strings.json") == load_json("translations/en.json")
    english = flatten(load_json("translations/en.json"))
    german = flatten(load_json("translations/de.json"))
    assert english.keys() == german.keys()
    for path, text in english.items():
        placeholders = sorted(re.findall(r"{\w+}", text))
        assert sorted(re.findall(r"{\w+}", german[path])) == placeholders, path


def test_every_error_is_translated() -> None:
    """Test no translation key in the code lacks its text."""
    code = "\n".join(path.read_text(encoding="utf-8") for path in COMPONENT.glob("*.py"))
    texts = load_json("strings.json")
    used = set(re.findall(r'_invalid\(\s*"(\w+)"', code))
    used |= set(re.findall(r'return "(\w+)", (?:None|{)', code))
    assert used == texts["exceptions"].keys()

    connect_errors = {
        f"{subject}_{problem}"
        for subject in ("fallback", "pleje")
        for problem in ("not_found", "conflict", "failed")
    } | {
        "cannot_connect",
        "connect_not_allowed",
        "invalid_auth",
        "invalid_url",
        "notify_entities_missing",
        "pleje_one_way",
        "pleje_one_way_no_reason",
    }
    assert texts["options"]["error"].keys() == connect_errors
    assert texts["config"]["error"].keys() == connect_errors | {
        "pair_denied",
        "pair_expired",
        "pair_invalid",
        "pair_pending",
        "pair_rate_limit",
        "pair_unsupported",
        "insufficient_scope",
        "not_vink",
        "redirected",
        "redirected_reauth",
        "unknown",
    }


@pytest.mark.parametrize(
    ("language", "advice"), [("en", "delete this entry"), ("de", "lösche diesen Eintrag")]
)
def test_text_for_the_entry_of_a_vink_that_is_gone(language: str, advice: str) -> None:
    """Test whoever signs in again after a reinstallation is not led in circles."""
    assert advice in load_json(f"translations/{language}.json")["config"]["abort"]["wrong_instance"]


def test_texts_for_one_way_connections() -> None:
    """Test the reason is shown if there is one, and never a gap without one."""
    texts = load_json("strings.json")
    for flow in ("config", "options"):
        assert "{reason}" in texts[flow]["error"]["pleje_one_way"]
        assert "{reason}" not in texts[flow]["error"]["pleje_one_way_no_reason"]


def test_selectors_are_translated() -> None:
    """Test every choice in an action has a text."""
    selectors = load_json("strings.json")["selector"]
    actions = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    for action, field, values in (
        ("report_alarm", "severity", SEVERITIES),
        ("silence_alarm", "scope", SCOPES),
        ("get_alarms", "state", STATES),
    ):
        select = actions[action]["fields"][field]["selector"]["select"]
        assert select["options"] == list(values)
        assert selectors[select["translation_key"]]["options"].keys() == set(values)
    event = load_json("strings.json")["entity"]["event"]["notification"]
    assert event["state_attributes"]["event_type"]["state"].keys() == set(EVENT_TYPES)


def test_texts_for_alarms() -> None:
    """Test both languages know the same sensors, all of which exist."""
    assert _GERMAN.sensors.keys() == _ENGLISH.sensors.keys()
    assert set(_GERMAN.sensors) <= set(BinarySensorDeviceClass)
    for texts in (_GERMAN, _ENGLISH):
        # Different kinds of alarms must not look the same
        titles = [*texts.sensors.values(), texts.sensor, texts.device_offline, texts.repair]
        assert len(set(titles)) == len(titles)


def test_entities_and_actions_have_names_and_icons() -> None:
    """Test entities, actions, and their fields are complete in all files."""
    texts = load_json("strings.json")
    icons = load_json("icons.json")
    actions = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    assert {platform: set(entities) for platform, entities in texts["entity"].items()} == {
        platform: set(entities) for platform, entities in icons["entity"].items()
    }
    assert set(actions) == set(texts["services"]) == set(icons["services"])
    for name, action in actions.items():
        assert set(action["fields"]) == set(texts["services"][name]["fields"]), name


async def test_actions_are_described(hass: HomeAssistant) -> None:
    """Test services.yaml describes exactly what is registered."""
    from custom_components.vink.services import async_setup_services  # noqa: PLC0415

    async_setup_services(hass)
    actions = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    services = hass.services.async_services_for_domain(DOMAIN)
    assert set(services) == set(actions)
    for name, service in services.items():
        assert isinstance(service.schema, vol.Schema)
        assert {str(key) for key in service.schema.schema} == set(actions[name]["fields"]), name


async def test_brand_images(hass: HomeAssistant) -> None:
    """Test Home Assistant finds the icons, and they have the right size."""
    custom = await async_get_custom_components(hass)
    assert custom[DOMAIN].has_branding is True
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        content = (COMPONENT / "brand" / name).read_bytes()
        assert struct.unpack(">II", content[16:24]) == (size, size)
