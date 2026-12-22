"""Test the automations in the README do what it says."""

from datetime import timedelta
from pathlib import Path
import re
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import yaml

from custom_components.vink.const import DOMAIN
from custom_components.vink.models import VinkSseEvent
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import API, INFO_PAYLOAD, advance, requests, setup_entry

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
LIGHT, OWN_ALARM, UPDATE = (
    yaml.safe_load(block) for block in re.findall(r"```yaml\n(.*?)```", README, re.DOTALL)
)


@pytest.fixture
async def vink(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    disable_sse: None,
) -> MockConfigEntry:
    """Set up a Vink without a name for the household, like the README assumes."""
    # An hour before three o'clock in Berlin
    freezer.move_to("2026-12-22T01:00:00+00:00")
    info = {**INFO_PAYLOAD, "haushalt_name": None}
    await setup_entry(hass, aioclient_mock, mock_config_entry, info=info)
    return mock_config_entry


async def automate(hass: HomeAssistant, automation: dict[str, Any]) -> None:
    """Set up an automation the way the user would."""
    config = {"automation": [{"alias": "README", **automation}]}
    assert await async_setup_component(hass, "automation", config)
    await hass.async_block_till_done()
    state = hass.states.get("automation.readme")
    assert state is not None
    assert state.state == STATE_ON


async def test_light(hass: HomeAssistant, vink: MockConfigEntry) -> None:
    """Test only critical alarms turn on the light, and each one does."""
    calls = async_mock_service(hass, "light", "turn_on")
    await automate(hass, LIGHT)
    coordinator = vink.runtime_data.coordinator
    for severity in ("warning", "critical", "critical"):
        payload = {"art": "alarm", "schwere": severity, "titel": "Test"}
        coordinator._handle_sse_event(VinkSseEvent("mitteilung", payload))
        await hass.async_block_till_done()
    coordinator._handle_sse_event(
        VinkSseEvent("mitteilung", {"art": "entwarnung", "schwere": "critical"})
    )
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[0].data["entity_id"] == ["light.hallway"]
    assert calls[0].data["color_name"] == "red"
    assert await hass.config_entries.async_unload(vink.entry_id)


async def test_own_alarm(
    hass: HomeAssistant, vink: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test the freezer raises an alarm after ten minutes, which ends by itself."""
    hass.states.async_set("sensor.freezer_temperature", "-18")
    await automate(hass, OWN_ALARM)
    hass.states.async_set("sensor.freezer_temperature", "-9.5")
    await advance(hass, freezer, timedelta(minutes=9))
    assert vink.runtime_data.reporter.async_get("freezer") is None
    await advance(hass, freezer, timedelta(minutes=1))
    alarm = vink.runtime_data.reporter.async_get("freezer")
    assert alarm is not None
    assert alarm.summary == "Freezer too warm"
    assert alarm.description == "-9.5 °C"
    assert alarm.severity == "critical"
    hass.states.async_set("sensor.freezer_temperature", "-16")
    await hass.async_block_till_done()
    assert vink.runtime_data.reporter.async_get("freezer") is None


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.usefixtures("vink")
async def test_maintenance_during_an_update(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    available: bool,
) -> None:
    """Test alarms are silent during the update, and only if there is one."""
    aioclient_mock.post(f"{API}/wartung", json={"bis": "2026-12-22T02:30:00.000Z"})
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": True})
    installs = async_mock_service(hass, "update", "install")
    hass.states.async_set("update.server", STATE_ON if available else STATE_OFF)
    await automate(hass, UPDATE)
    await advance(hass, freezer, timedelta(hours=1))
    assert len(installs) == int(available)
    started = requests(aioclient_mock, "POST", "/wartung")
    assert started == (
        [{"minuten": 30, "auch_kritisches": False, "anlass": "Update of the server"}]
        if available
        else []
    )
    assert len(requests(aioclient_mock, "DELETE", "/wartung")) == int(available)
    # Otherwise it waits for the next night
    await hass.services.async_call(
        "automation", "turn_off", target={"entity_id": "automation.readme"}, blocking=True
    )


def test_everything_is_mentioned() -> None:
    """Test the README names all actions, their fields, and all intents."""
    component = Path(__file__).parent.parent / "custom_components" / DOMAIN
    actions = yaml.safe_load((component / "services.yaml").read_text(encoding="utf-8"))
    for name, action in actions.items():
        assert f"`vink.{name}`" in README
        for field in action["fields"]:
            assert f"`{field}`" in README or f"`{field}: " in README, f"{name}: {field}"
    code = (component / "const.py").read_text(encoding="utf-8")
    for name in re.findall(r'^INTENT_\w+: Final = "(\w+)"', code, re.MULTILINE):
        assert f"`{name}`" in README
