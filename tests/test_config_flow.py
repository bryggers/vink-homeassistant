"""Tests for the Vink config, reauth, reconfigure, and options flows."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import (
    CONF_BATTERIES,
    CONF_BATTERY_EXCLUDE,
    CONF_BATTERY_THRESHOLD,
    CONF_DEVICE_EXCLUDE,
    CONF_DEVICE_MINUTES,
    CONF_DEVICES,
    CONF_FALLBACK,
    CONF_MAINTENANCE_MINUTES,
    CONF_NOTIFY_ENTITIES,
    CONF_POLLING_INTERVAL,
    CONF_REPAIRS,
    CONF_SENSOR_DELAY,
    CONF_SENSORS,
    DOMAIN,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er

from .conftest import (
    API,
    API_KEY,
    BASE_URL,
    INFO_PAYLOAD,
    INSTANCE_ID,
    PHONE,
    make_entry,
    mock_standard_endpoints,
    setup_entry,
)

INFO_URL = f"{API}/info"
OTHER_INSTANCE = {**INFO_PAYLOAD, "instanz_id": "99999999-0000-4000-8000-000000000000"}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Do not set up entries the flow creates."""
    with patch("custom_components.vink.async_setup_entry", return_value=True) as mock:
        yield mock


async def start_user_flow(hass: HomeAssistant, user_input: dict[str, Any]) -> dict[str, Any]:
    """Open the form and submit it."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return dict(await hass.config_entries.flow.async_configure(result["flow_id"], user_input))


async def finish(hass: HomeAssistant, result: dict[str, Any]) -> dict[str, Any]:
    """Go through the connect step without the fallback."""
    assert result["step_id"] == "connect"
    return dict(
        await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_FALLBACK: False})
    )


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("household", "title"), [("Musterhaus", "Vink (Musterhaus)"), (None, "Vink")]
)
async def test_user_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    household: str | None,
    title: str,
) -> None:
    """Test setup by address and key."""
    aioclient_mock.get(INFO_URL, json={**INFO_PAYLOAD, "haushalt_name": household})
    aioclient_mock.post(f"{API}/verbund", json={"app": "vink"})
    result = await start_user_flow(hass, {CONF_URL: f" {BASE_URL}/ ", CONF_API_KEY: f" {API_KEY} "})
    result = await finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == title
    assert result["data"] == {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY}
    assert result["options"] == {CONF_NOTIFY_ENTITIES: []}
    assert result["result"].unique_id == INSTANCE_ID


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    "path", ["/einstellungen/schluessel", "/anmelden?weiter=%2F", "/#x", "/api/v1/"]
)
async def test_setup_with_the_address_of_a_page(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, path: str
) -> None:
    """Test whoever copies the address from the browser ends up at Vink itself."""
    aioclient_mock.get(INFO_URL, json=INFO_PAYLOAD)
    aioclient_mock.post(f"{API}/verbund", json={"app": "vink"})
    result = await start_user_flow(hass, {CONF_URL: f"{BASE_URL}{path}", CONF_API_KEY: API_KEY})
    result = await finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == BASE_URL


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("url", "answer", "errors"),
    [
        ("ftp://vink.example.net", {"json": INFO_PAYLOAD}, {CONF_URL: "invalid_url"}),
        ("vink.example.net", {"json": INFO_PAYLOAD}, {CONF_URL: "invalid_url"}),
        ("http://vink.example.net:abc", {"json": INFO_PAYLOAD}, {CONF_URL: "invalid_url"}),
        ("http://[kaputt", {"json": INFO_PAYLOAD}, {CONF_URL: "invalid_url"}),
        (BASE_URL, {"status": 301}, {"base": "redirected"}),
        (BASE_URL, {"status": 401, "json": {"fehler": "x"}}, {"base": "invalid_auth"}),
        (BASE_URL, {"status": 403, "json": {"fehler": "x"}}, {"base": "insufficient_scope"}),
        # These keys may ask who is there, but that is not enough
        (
            BASE_URL,
            {"json": {**INFO_PAYLOAD, "bereich": "melden"}},
            {"base": "insufficient_scope"},
        ),
        (
            BASE_URL,
            {"json": {**INFO_PAYLOAD, "bereich": "lesen"}},
            {"base": "insufficient_scope"},
        ),
        (BASE_URL, {"status": 404, "text": "Not found"}, {"base": "not_vink"}),
        (BASE_URL, {"json": {"version": "0.1.0", "instanz_id": "x"}}, {"base": "not_vink"}),
        (BASE_URL, {"json": {**INFO_PAYLOAD, "app": "pleje"}}, {"base": "not_vink"}),
        (BASE_URL, {"exc": aiohttp.ClientError("down")}, {"base": "cannot_connect"}),
        (BASE_URL, {"exc": RuntimeError("boom")}, {"base": "unknown"}),
    ],
)
async def test_user_flow_errors_and_recovery(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    url: str,
    answer: dict[str, Any],
    errors: dict[str, str],
) -> None:
    """Test every error is shown and the form can be sent again."""
    aioclient_mock.get(INFO_URL, **answer)
    result = await start_user_flow(hass, {CONF_URL: url, CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    aioclient_mock.clear_requests()
    aioclient_mock.get(INFO_URL, json=INFO_PAYLOAD)
    aioclient_mock.post(f"{API}/verbund", json={"app": "vink"})
    retried = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY}
    )
    finished = await finish(hass, dict(retried))
    assert finished["type"] is FlowResultType.CREATE_ENTRY


async def test_new_setup_replaces_an_abandoned_form(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A form left open must not block a new attempt, and only one stays open."""
    aioclient_mock.get(INFO_URL, json=INFO_PAYLOAD)
    data = {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY}
    first = await start_user_flow(hass, data)
    assert first["step_id"] == "connect"
    second = await start_user_flow(hass, data)
    assert second["step_id"] == "connect"
    open_flows = hass.config_entries.flow.async_progress_by_handler("vink")
    assert [flow["flow_id"] for flow in open_flows] == [second["flow_id"]]


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the same server cannot be added twice."""
    mock_config_entry.add_to_hass(hass)
    aioclient_mock.get(INFO_URL, json=INFO_PAYLOAD)
    result = await start_user_flow(hass, {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("disable_sse")
async def test_reauth_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test a rejected key can be replaced, but only by one for the same server."""
    entry = mock_config_entry
    await setup_entry(hass, aioclient_mock, entry)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    placeholders = result["description_placeholders"]
    assert placeholders is not None
    assert placeholders["url"] == BASE_URL

    for answer, error in (
        ({"status": 401, "json": {"fehler": "abgelehnt"}}, "invalid_auth"),
        ({"json": {**INFO_PAYLOAD, "bereich": "melden"}}, "insufficient_scope"),
    ):
        aioclient_mock.clear_requests()
        aioclient_mock.get(INFO_URL, **answer)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "vink_bad"}
        )
        assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    aioclient_mock.get(INFO_URL, json=OTHER_INSTANCE)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "vink_other"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_instance"
    assert entry.data[CONF_API_KEY] == API_KEY

    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "vink_new"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {CONF_URL: BASE_URL, CONF_API_KEY: "vink_new"}


@pytest.mark.usefixtures("disable_sse")
async def test_reconfigure_flow(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test address and key can be changed, and everything else is kept."""
    entry = make_entry(data={"home_assistant_url": "http://ha.example.net"})
    await setup_entry(hass, aioclient_mock, entry)

    async def _reconfigure(user_input: dict[str, str]) -> dict[str, Any]:
        opened = await entry.start_reconfigure_flow(hass)
        assert opened["step_id"] == "reconfigure"
        result = await hass.config_entries.flow.async_configure(opened["flow_id"], user_input)
        await hass.async_block_till_done()
        return dict(result)

    result = await _reconfigure({CONF_URL: "kaputt", CONF_API_KEY: API_KEY})
    assert result["errors"] == {CONF_URL: "invalid_url"}
    hass.config_entries.flow.async_abort(result["flow_id"])

    new_url = "https://vink-new.example.net"
    mock_standard_endpoints(
        aioclient_mock, base_url=new_url, info={**INFO_PAYLOAD, "haushalt_name": "Neu"}
    )
    result = await _reconfigure({CONF_URL: f"{new_url}/", CONF_API_KEY: "vink_new"})
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        CONF_URL: new_url,
        CONF_API_KEY: "vink_new",
        "home_assistant_url": "http://ha.example.net",
    }
    assert entry.title == "Vink (Neu)"
    assert entry.state is ConfigEntryState.LOADED


async def open_options(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> dict[str, Any]:
    """Open a step of the options through the menu."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert step in (result["menu_options"] or ())
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step
    return dict(result)


@pytest.mark.usefixtures("disable_sse")
async def test_options_settings(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test general options take effect, and other options stay."""
    entry = make_entry(options={CONF_BATTERIES: True})
    await setup_entry(hass, aioclient_mock, entry)
    result = await open_options(hass, entry, "settings")
    # The frontend sends all numbers as floats
    saved = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MAINTENANCE_MINUTES: 30.0, CONF_POLLING_INTERVAL: 120.0}
    )
    await hass.async_block_till_done()
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_BATTERIES: True,
        CONF_MAINTENANCE_MINUTES: 30,
        CONF_POLLING_INTERVAL: 120,
        "record_details": False,
    }
    assert isinstance(entry.options[CONF_MAINTENANCE_MINUTES], int)
    assert entry.runtime_data.coordinator.update_interval.total_seconds() == 120


@pytest.mark.usefixtures("disable_sse")
async def test_options_report(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test choosing what is reported, and emptying a list again."""
    entry = make_entry(options={CONF_NOTIFY_ENTITIES: [PHONE], CONF_MAINTENANCE_MINUTES: 30})
    await setup_entry(hass, aioclient_mock, entry)
    result = await open_options(hass, entry, "report")
    # The alarm sensors of Vink itself would keep themselves alive
    [own, *_] = [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.domain == "binary_sensor"
    ]
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(result["flow_id"], {CONF_SENSORS: [own]})

    chosen = {
        CONF_SENSORS: ["binary_sensor.water"],
        CONF_SENSOR_DELAY: 5,
        CONF_BATTERIES: True,
        CONF_BATTERY_THRESHOLD: 20,
        CONF_BATTERY_EXCLUDE: ["abc"],
        CONF_DEVICES: True,
        CONF_DEVICE_MINUTES: 120,
        CONF_DEVICE_EXCLUDE: ["def"],
        CONF_REPAIRS: True,
    }
    await hass.config_entries.options.async_configure(result["flow_id"], chosen)
    await hass.async_block_till_done()
    kept = {CONF_NOTIFY_ENTITIES: [PHONE], CONF_MAINTENANCE_MINUTES: 30}
    assert entry.options == {**kept, **chosen}
    statistics = entry.runtime_data.reporter.async_get_statistics()
    assert statistics["sources"] == ["sensor", "battery", "device", "repair"]

    # The form shows what is set, and a field that is emptied is not sent at all
    result = await open_options(hass, entry, "report")
    suggested = {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    }
    assert suggested == chosen
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_BATTERIES: False, CONF_DEVICES: False, CONF_REPAIRS: False}
    )
    await hass.async_block_till_done()
    assert entry.options == {
        **kept,
        CONF_SENSORS: [],
        CONF_SENSOR_DELAY: 0,
        CONF_BATTERIES: False,
        CONF_BATTERY_THRESHOLD: 10,
        CONF_BATTERY_EXCLUDE: [],
        CONF_DEVICES: False,
        CONF_DEVICE_MINUTES: 60,
        CONF_DEVICE_EXCLUDE: [],
        CONF_REPAIRS: False,
    }
    assert entry.runtime_data.reporter.async_get_statistics()["sources"] == []


@pytest.mark.usefixtures("disable_sse")
@pytest.mark.parametrize(
    ("step", "user_input"),
    [
        ("settings", {CONF_MAINTENANCE_MINUTES: 0}),
        ("settings", {CONF_MAINTENANCE_MINUTES: 10081}),
        ("report", {CONF_BATTERY_THRESHOLD: 51}),
        ("report", {CONF_DEVICE_MINUTES: 4}),
        ("report", {CONF_SENSORS: ["sensor.temperature"]}),
    ],
)
async def test_options_limits(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    step: str,
    user_input: dict[str, Any],
) -> None:
    """Test values that would not work are refused."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    result = await open_options(hass, mock_config_entry, step)
    with pytest.raises((InvalidData, vol.Invalid)):
        await hass.config_entries.options.async_configure(result["flow_id"], user_input)


@pytest.mark.usefixtures("disable_sse")
async def test_options_without_vink(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test everything but the connections can be changed while Vink is away."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.get(INFO_URL, exc=aiohttp.ClientError("down"))
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["menu_options"] == ["report", "settings"]


@pytest.mark.usefixtures("disable_sse")
async def test_read_only_offers_only_settings(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry, info={**INFO_PAYLOAD, "freigaben": {}})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["menu_options"] == ["settings"]
    aioclient_mock.mock_calls.clear()
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not aioclient_mock.mock_calls
