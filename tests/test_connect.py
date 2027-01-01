"""Tests for connecting Vink with Home Assistant and Pleje."""

from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.vink.const import (
    CONF_CONNECT_PLEJE,
    CONF_FALLBACK,
    CONF_HOME_ASSISTANT_URL,
    CONF_NOTIFY_ENTITIES,
    CONF_PLEJE_ENTRY,
    CONF_PLEJE_REPORTS,
    CONF_REPLACE_FALLBACK,
    CONF_REPLACE_PLEJE,
    DOMAIN,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_WEBHOOK_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.network import NoURLAvailableError

from .conftest import (
    API,
    API_KEY,
    BASE_URL,
    HA_URL,
    PHONE,
    PLEJE_KEY,
    PLEJE_URL,
    WEBHOOK_ID,
    features,
    is_listening,
    make_entry,
    mock_standard_endpoints,
    requests,
    setup_entry,
)

EXTERNAL_URL = "https://ha.example.net"
VERBUND_URL = f"{API}/verbund"
CONNECTED = {"app": "vink", "instanz_id": "x", "version": "0.2.0", "gegenseitig": True}
WITH_FALLBACK = {
    CONF_FALLBACK: True,
    CONF_NOTIFY_ENTITIES: [PHONE],
    CONF_HOME_ASSISTANT_URL: HA_URL,
}


@pytest.fixture(autouse=True)
async def addresses(hass: HomeAssistant) -> None:
    """Give Home Assistant one address nearby and one for browsers everywhere."""
    await hass.config.async_update(internal_url=HA_URL, external_url=EXTERNAL_URL)


@pytest.fixture
def mock_setup_entry() -> Generator[None]:
    """Do not set up entries the flow creates."""
    with patch("custom_components.vink.async_setup_entry", return_value=True):
        yield


def add_pleje(hass: HomeAssistant, title: str = "Pleje", **changes: Any) -> MockConfigEntry:
    """Add a loaded entry of the Pleje integration."""
    entry = MockConfigEntry(
        **{
            "domain": "pleje",
            "title": title,
            "data": {CONF_URL: PLEJE_URL, CONF_API_KEY: PLEJE_KEY},
            "state": ConfigEntryState.LOADED,
            **changes,
        }
    )
    entry.add_to_hass(hass)
    return entry


async def open_connect(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, info: dict[str, Any]
) -> dict[str, Any]:
    """Go through the first form and return what follows."""
    aioclient_mock.get(f"{API}/info", json=info)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={CONF_URL: BASE_URL, CONF_API_KEY: API_KEY},
    )
    assert result["step_id"] == "connect"
    return dict(result)


async def submit(
    hass: HomeAssistant, result: dict[str, Any], user_input: dict[str, Any]
) -> dict[str, Any]:
    """Send the connect form."""
    return dict(await hass.config_entries.flow.async_configure(result["flow_id"], user_input))


def suggested(result: dict[str, Any]) -> dict[str, Any]:
    """Return the fields of a form with what they are filled in with."""
    fields = {}
    for key in result["data_schema"].schema:
        description = key.description or {}
        default = key.default() if callable(key.default) else None
        fields[str(key)] = description.get("suggested_value", default)
    return fields


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_offers_what_is_useful(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the form depends on the server, and on Pleje being set up here."""
    result = await open_connect(hass, aioclient_mock, features())
    fallback = {CONF_FALLBACK: False, CONF_NOTIFY_ENTITIES: [], CONF_HOME_ASSISTANT_URL: HA_URL}
    assert suggested(result) == fallback
    hass.config_entries.flow.async_abort(result["flow_id"])

    hass.states.async_set(PHONE, STATE_UNAVAILABLE)
    aioclient_mock.clear_requests()
    result = await open_connect(hass, aioclient_mock, features())
    assert suggested(result)[CONF_FALLBACK] is False
    hass.config_entries.flow.async_abort(result["flow_id"])

    hass.states.async_set(PHONE, "unknown")
    aioclient_mock.clear_requests()
    result = await open_connect(hass, aioclient_mock, features())
    assert suggested(result)[CONF_FALLBACK] is False
    hass.config_entries.flow.async_abort(result["flow_id"])

    # Vink already has a fallback, and Pleje is of no use or connected
    add_pleje(hass, state=ConfigEntryState.SETUP_RETRY)
    add_pleje(hass, data={})
    aioclient_mock.clear_requests()
    result = await open_connect(hass, aioclient_mock, features(ersatzweg=True))
    assert suggested(result) == {**fallback, CONF_FALLBACK: False}
    hass.config_entries.flow.async_abort(result["flow_id"])
    add_pleje(hass)
    aioclient_mock.clear_requests()
    result = await open_connect(hass, aioclient_mock, features(pleje=True))
    assert CONF_CONNECT_PLEJE not in suggested(result)
    hass.config_entries.flow.async_abort(result["flow_id"])

    aioclient_mock.clear_requests()
    result = await open_connect(hass, aioclient_mock, features())
    assert suggested(result) == {
        **fallback,
        CONF_CONNECT_PLEJE: False,
        CONF_PLEJE_REPORTS: True,
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_connect_both(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test Vink gets to know Pleje and the webhook, which already listens by then."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())
    listening: list[bool] = []

    async def _answer(method: str, url: Any, data: dict[str, Any]) -> AiohttpClientMockResponse:
        if data["app"] == "home_assistant":
            listening.append(is_listening(hass, data["ersatz_url"].rpartition("/")[2]))
        return AiohttpClientMockResponse(method, url, json=CONNECTED)

    aioclient_mock.post(VERBUND_URL, side_effect=_answer)
    result = await submit(
        hass,
        result,
        {
            **WITH_FALLBACK,
            CONF_HOME_ASSISTANT_URL: f"{HA_URL}/",
            CONF_CONNECT_PLEJE: True,
            CONF_PLEJE_REPORTS: False,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert listening == [True]
    webhook_id = result["data"][CONF_WEBHOOK_ID]
    assert len(webhook_id) == 64
    assert result["data"] == {
        CONF_URL: BASE_URL,
        CONF_API_KEY: API_KEY,
        CONF_WEBHOOK_ID: webhook_id,
        CONF_HOME_ASSISTANT_URL: HA_URL,
    }
    assert result["options"] == {CONF_NOTIFY_ENTITIES: [PHONE]}
    assert requests(aioclient_mock, "POST", "/verbund") == [
        {
            "app": "pleje",
            "url": PLEJE_URL,
            "schluessel": PLEJE_KEY,
            "leihweise": True,
            "deine_url": BASE_URL,
            "melden": False,
            "ersetzen": False,
        },
        {
            "app": "home_assistant",
            "link": EXTERNAL_URL,
            "ersatz_url": f"{HA_URL}/api/webhook/{webhook_id}",
            "ersetzen": False,
        },
    ]


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    "answer",
    [
        {"json": CONNECTED},
        # Vink only shows this connection, so it is no reason to give up
        {"status": 500, "json": {"fehler": "x"}},
        {"exc": aiohttp.ClientError("down")},
    ],
)
async def test_without_fallback(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, answer: dict[str, Any]
) -> None:
    """Test Home Assistant introduces itself in any case, but without a webhook."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())
    aioclient_mock.post(VERBUND_URL, **answer)
    result = await submit(hass, result, {CONF_FALLBACK: False, CONF_CONNECT_PLEJE: False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_WEBHOOK_ID not in result["data"]
    assert result["options"] == {CONF_NOTIFY_ENTITIES: []}
    assert requests(aioclient_mock, "POST", "/verbund") == [
        {"app": "home_assistant", "link": EXTERNAL_URL}
    ]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_home_assistant_without_an_address(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the address stays empty if Home Assistant does not know it."""
    with patch("custom_components.vink.helpers.get_url", side_effect=NoURLAvailableError):
        result = await open_connect(hass, aioclient_mock, features())
        assert suggested(result)[CONF_HOME_ASSISTANT_URL] is None
        aioclient_mock.post(VERBUND_URL, json=CONNECTED)
        result = await submit(hass, result, WITH_FALLBACK)
        # The one that was typed in is better than none
        assert requests(aioclient_mock, "POST", "/verbund")[-1]["link"] == HA_URL

        await hass.config_entries.async_remove(result["result"].entry_id)
        result = await open_connect(hass, aioclient_mock, features())
        await submit(hass, result, {CONF_FALLBACK: False})
        assert requests(aioclient_mock, "POST", "/verbund")[-1] == {
            "app": "home_assistant",
            "link": None,
        }


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("answer", "field", "error"),
    [
        ({"status": 422, "json": {"fehler": "x"}}, CONF_HOME_ASSISTANT_URL, "fallback_not_found"),
        ({"status": 409, "json": {"fehler": "x"}}, CONF_FALLBACK, "fallback_conflict"),
        ({"status": 403, "json": {"fehler": "x"}}, CONF_FALLBACK, "connect_not_allowed"),
        ({"status": 401, "json": {"fehler": "x"}}, CONF_FALLBACK, "invalid_auth"),
        ({"status": 500, "json": {"fehler": "x"}}, CONF_FALLBACK, "fallback_failed"),
        ({"exc": aiohttp.ClientError("x")}, CONF_FALLBACK, "cannot_connect"),
    ],
)
async def test_fallback_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    answer: dict[str, Any],
    field: str,
    error: str,
) -> None:
    """Test a refused fallback says why, keeps what was typed in, and can be skipped."""
    result = await open_connect(hass, aioclient_mock, features())
    aioclient_mock.post(VERBUND_URL, **answer)
    other_url = "http://192.0.2.10:8123"
    result = await submit(hass, result, {**WITH_FALLBACK, CONF_HOME_ASSISTANT_URL: other_url})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {field: error}
    assert "x" in result["description_placeholders"]["reason"]
    fields = suggested(result)
    assert fields[CONF_HOME_ASSISTANT_URL] == other_url
    assert fields[CONF_NOTIFY_ENTITIES] == [PHONE]
    assert (CONF_REPLACE_FALLBACK in fields) is (error == "fallback_conflict")

    result = await submit(hass, result, {CONF_FALLBACK: False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_WEBHOOK_ID not in result["data"]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_replace_another_fallback(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test another fallback is only replaced if the user says so."""
    result = await open_connect(hass, aioclient_mock, features(ersatzweg=True))

    async def _answer(method: str, url: Any, data: dict[str, Any]) -> AiohttpClientMockResponse:
        if data["ersetzen"]:
            return AiohttpClientMockResponse(method, url, json=CONNECTED)
        return AiohttpClientMockResponse(method, url, status=409, json={"fehler": "Schon da"})

    aioclient_mock.post(VERBUND_URL, side_effect=_answer)
    result = await submit(hass, result, WITH_FALLBACK)
    assert suggested(result)[CONF_REPLACE_FALLBACK] is False
    result = await submit(hass, result, {**WITH_FALLBACK, CONF_REPLACE_FALLBACK: False})
    assert result["errors"] == {CONF_FALLBACK: "fallback_conflict"}
    result = await submit(hass, result, {**WITH_FALLBACK, CONF_REPLACE_FALLBACK: True})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # It was the same webhook all the time
    urls = {body["ersatz_url"] for body in requests(aioclient_mock, "POST", "/verbund")}
    assert urls == {f"{HA_URL}/api/webhook/{result['data'][CONF_WEBHOOK_ID]}"}


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("changes", "errors"),
    [
        ({CONF_NOTIFY_ENTITIES: []}, {CONF_NOTIFY_ENTITIES: "notify_entities_missing"}),
        ({CONF_HOME_ASSISTANT_URL: "http://ha:65536"}, {CONF_HOME_ASSISTANT_URL: "invalid_url"}),
        ({CONF_HOME_ASSISTANT_URL: ""}, {CONF_HOME_ASSISTANT_URL: "invalid_url"}),
        ({CONF_HOME_ASSISTANT_URL: "ha.example.net"}, {CONF_HOME_ASSISTANT_URL: "invalid_url"}),
    ],
)
async def test_incomplete_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    changes: dict[str, Any],
    errors: dict[str, str],
) -> None:
    """Test nothing is connected while something is missing."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())
    result = await submit(hass, result, {**WITH_FALLBACK, **changes})
    assert result["errors"] == errors
    assert not requests(aioclient_mock, "POST", "/verbund")


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("status", "error"), [(422, "pleje_not_found"), (409, "pleje_conflict"), (500, "pleje_failed")]
)
async def test_pleje_errors_come_first(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, error: str
) -> None:
    """Test Vink does not learn about the webhook while Pleje still fails."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())
    aioclient_mock.post(VERBUND_URL, status=status, json={"fehler": "Kein Pleje"})
    result = await submit(hass, result, {**WITH_FALLBACK, CONF_CONNECT_PLEJE: True})
    assert result["errors"] == {CONF_CONNECT_PLEJE: error}
    assert result["description_placeholders"] == {"reason": "Kein Pleje"}
    assert [body["app"] for body in requests(aioclient_mock, "POST", "/verbund")] == ["pleje"]
    assert (CONF_REPLACE_PLEJE in suggested(result)) is (status == 409)

    aioclient_mock.clear_requests()
    aioclient_mock.post(VERBUND_URL, json=CONNECTED)
    if status == 409:
        result = await submit(
            hass, result, {**WITH_FALLBACK, CONF_CONNECT_PLEJE: True, CONF_REPLACE_PLEJE: True}
        )
        assert requests(aioclient_mock, "POST", "/verbund")[0]["ersetzen"] is True
    else:
        result = await submit(hass, result, {**WITH_FALLBACK, CONF_CONNECT_PLEJE: False})
        assert len(requests(aioclient_mock, "POST", "/verbund")) == 1
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_pleje_is_not_connected_twice(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test Pleje disappears from the form once it is connected."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())

    async def _answer(method: str, url: Any, data: dict[str, Any]) -> AiohttpClientMockResponse:
        if data["app"] == "pleje":
            return AiohttpClientMockResponse(method, url, json=CONNECTED)
        return AiohttpClientMockResponse(method, url, status=422, json={"fehler": "Kein HA"})

    aioclient_mock.post(VERBUND_URL, side_effect=_answer)
    result = await submit(hass, result, {**WITH_FALLBACK, CONF_CONNECT_PLEJE: True})
    assert result["errors"] == {CONF_HOME_ASSISTANT_URL: "fallback_not_found"}
    assert CONF_CONNECT_PLEJE not in suggested(result)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_empty_ha_with_pleje_app(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Do not require a phone or send the Supervisor address to Docker by default."""
    add_pleje(
        hass, data={CONF_URL: "http://abc-pleje:3000", CONF_API_KEY: PLEJE_KEY, "slug": "abc_pleje"}
    )
    result = await open_connect(hass, aioclient_mock, features())
    assert suggested(result)[CONF_CONNECT_PLEJE] is False
    assert suggested(result)[CONF_FALLBACK] is False
    aioclient_mock.post(VERBUND_URL, json=CONNECTED)
    result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert requests(aioclient_mock, "POST", "/verbund") == [
        {"app": "home_assistant", "link": EXTERNAL_URL}
    ]


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize("mutual", [False, "false", None])
async def test_pleje_one_way_can_be_skipped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mutual: Any
) -> None:
    """Keep the form open if Pleje did not confirm the return path."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())
    aioclient_mock.post(VERBUND_URL, json={**CONNECTED, "gegenseitig": mutual})
    result = await submit(hass, result, {CONF_CONNECT_PLEJE: True})
    assert result["errors"] == {CONF_CONNECT_PLEJE: "pleje_one_way_no_reason"}
    assert CONF_CONNECT_PLEJE in suggested(result)
    aioclient_mock.clear_requests()
    aioclient_mock.post(VERBUND_URL, json=CONNECTED)
    result = await submit(hass, result, {CONF_CONNECT_PLEJE: False})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("disable_sse")
@pytest.mark.parametrize("through_options", [False, True])
async def test_one_way_pleje_says_why(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, through_options: bool
) -> None:
    """Test both forms pass on why Pleje does not know Vink."""
    add_pleje(hass)
    if through_options:
        entry = make_entry()
        await setup_entry(hass, aioclient_mock, entry)
        manager: Any = hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "connect"})
    else:
        manager = hass.config_entries.flow
        form = await open_connect(hass, aioclient_mock, features())
    assert form["step_id"] == "connect"

    reason = "Pleje ist schon mit einem anderen Vink verbunden."
    answer = {**CONNECTED, "gegenseitig": False, "grund": reason}
    aioclient_mock.post(VERBUND_URL, json=answer)
    user_input = {CONF_FALLBACK: False, CONF_CONNECT_PLEJE: True}
    result = await manager.async_configure(form["flow_id"], user_input)
    assert result["errors"] == {CONF_CONNECT_PLEJE: "pleje_one_way"}
    assert result["description_placeholders"] == {"reason": reason}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_empty_ha_retries_pleje_return_path(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Retry Docker pairing without enabling a fallback or changing reports."""
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, features())
    attempts: list[dict[str, Any]] = []

    async def _answer(method: str, url: Any, data: dict[str, Any]) -> AiohttpClientMockResponse:
        attempts.append(data)
        return AiohttpClientMockResponse(
            method, url, json={**CONNECTED, "gegenseitig": len(attempts) > 1}
        )

    aioclient_mock.post(VERBUND_URL, side_effect=_answer)
    result = await submit(hass, result, {CONF_CONNECT_PLEJE: True, CONF_PLEJE_REPORTS: False})
    assert result["errors"] == {CONF_CONNECT_PLEJE: "pleje_one_way_no_reason"}
    assert suggested(result)[CONF_PLEJE_REPORTS] is False
    assert suggested(result)[CONF_FALLBACK] is False
    assert len(attempts) == 1
    result = await submit(hass, result, suggested(result))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [body["app"] for body in attempts] == ["pleje", "pleje", "home_assistant"]
    assert attempts[0] == attempts[1]
    assert attempts[1]["melden"] is False
    assert "ersatz_url" not in attempts[2]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_choose_between_two_pleje_servers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the user decides which Pleje belongs to this Vink."""
    old = add_pleje(hass, "Pleje (Zuhause)")
    new = add_pleje(
        hass,
        "Pleje (Ferienhaus)",
        data={CONF_URL: "http://pleje2.example.net", CONF_API_KEY: "pleje_2"},
    )
    result = await open_connect(hass, aioclient_mock, features())
    assert suggested(result)[CONF_PLEJE_ENTRY] == new.entry_id

    aioclient_mock.post(VERBUND_URL, json=CONNECTED)
    result = await submit(
        hass,
        result,
        {CONF_FALLBACK: False, CONF_CONNECT_PLEJE: True, CONF_PLEJE_ENTRY: old.entry_id},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    body = requests(aioclient_mock, "POST", "/verbund")[0]
    assert body["url"] == old.data[CONF_URL]
    assert body["schluessel"] == old.data[CONF_API_KEY]
    assert body["melden"] is True


@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_reinstalled_pleje_is_the_one_to_connect(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test an entry whose key was rejected is not offered.

    After a reinstallation it stays loaded until Home Assistant restarts, right next
    to the entry that works, and both have the same name.
    """
    add_pleje(hass, "Pleje")
    gone = add_pleje(hass, "Pleje", data={CONF_URL: "http://pleje", CONF_API_KEY: "pleje_gone"})
    with patch.object(
        type(gone),
        "async_get_active_flows",
        lambda entry, _hass, sources: ["flow"] if entry is gone and "reauth" in sources else [],
    ):
        result = await open_connect(hass, aioclient_mock, features())
    # One is left, so there is nothing to choose from
    assert CONF_PLEJE_ENTRY not in suggested(result)


@pytest.mark.usefixtures("disable_sse")
async def test_change_the_fallback_through_the_options(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test turning the fallback on later, changing it, and turning it off again."""
    entry = make_entry(options={"batteries": True})
    await setup_entry(hass, aioclient_mock, entry)
    aioclient_mock.post(VERBUND_URL, json=CONNECTED)

    async def _open() -> dict[str, Any]:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["menu_options"] == ["report", "settings", "connect"]
        return dict(
            await hass.config_entries.options.async_configure(
                result["flow_id"], {"next_step_id": "connect"}
            )
        )

    async def _submit(result: dict[str, Any], user_input: dict[str, Any]) -> dict[str, Any]:
        done = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
        await hass.async_block_till_done()
        return dict(done)

    result = await _submit(await _open(), WITH_FALLBACK)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    assert entry.options == {"batteries": True, CONF_NOTIFY_ENTITIES: [PHONE]}
    # The entry has been reloaded and listens now
    assert is_listening(hass, webhook_id)

    # Our own fallback is on, although Vink says that there is one
    aioclient_mock.clear_requests()
    aioclient_mock.post(VERBUND_URL, json=CONNECTED)
    mock_standard_endpoints(aioclient_mock, info=features(ersatzweg=True))
    result = await _open()
    assert suggested(result) == WITH_FALLBACK
    new_url = "http://ha-new.example.net"
    result = await _submit(
        result,
        {
            CONF_FALLBACK: True,
            CONF_NOTIFY_ENTITIES: ["notify.tablet"],
            CONF_HOME_ASSISTANT_URL: new_url,
        },
    )
    assert entry.data[CONF_WEBHOOK_ID] == webhook_id
    assert entry.data[CONF_HOME_ASSISTANT_URL] == new_url
    assert entry.options[CONF_NOTIFY_ENTITIES] == ["notify.tablet"]

    result = await _submit(await _open(), {CONF_FALLBACK: False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data == {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY}
    assert entry.options == {"batteries": True, CONF_NOTIFY_ENTITIES: []}
    assert requests(aioclient_mock, "POST", "/verbund")[-1] == {
        "app": "home_assistant",
        "link": EXTERNAL_URL,
    }
    assert not is_listening(hass, webhook_id)


@pytest.mark.usefixtures("disable_sse")
async def test_fallback_is_not_turned_off_behind_the_back_of_vink(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test Vink must not go on sending alarms to a webhook where nobody listens."""
    entry = make_entry(data={CONF_WEBHOOK_ID: WEBHOOK_ID}, options={CONF_NOTIFY_ENTITIES: [PHONE]})
    await setup_entry(hass, aioclient_mock, entry)
    aioclient_mock.post(VERBUND_URL, status=500, json={"fehler": "Oje"})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "connect"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_FALLBACK: False}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_FALLBACK: "fallback_failed"}
    assert entry.data[CONF_WEBHOOK_ID] == WEBHOOK_ID


@pytest.mark.usefixtures("disable_sse")
@pytest.mark.parametrize("answer", [{"json": {}}, {"exc": aiohttp.ClientError("down")}])
async def test_removing_the_entry_says_goodbye(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    answer: dict[str, Any],
) -> None:
    """Test the entry goes, whether or not Vink can still be told about it."""
    entry = make_entry(data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    await setup_entry(hass, aioclient_mock, entry)
    aioclient_mock.delete(f"{VERBUND_URL}/home_assistant", **answer)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.config_entries.async_entries(DOMAIN)
    assert len(requests(aioclient_mock, "DELETE", "/verbund/home_assistant")) == 1
    assert requests(aioclient_mock, "PUT", "/alarme")[-1] == {"alarme": []}
    assert ("Vink could not be told" in caplog.text) is ("exc" in answer)
    assert WEBHOOK_ID not in "".join(
        record.getMessage() for record in caplog.records if "vink" in record.name
    )
    assert not is_listening(hass, WEBHOOK_ID)


@pytest.mark.usefixtures("disable_sse")
async def test_disabling_the_entry_ends_its_alarms(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test no alarm goes on that nobody can end, but the connection stays for later."""
    entry = make_entry(data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    await setup_entry(hass, aioclient_mock, entry)
    data = {"title": "x", "message": "x", "alarm_id": "1"}
    await hass.services.async_call(DOMAIN, "report_alarm", data, blocking=True)
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, config_entries.ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert requests(aioclient_mock, "PUT", "/alarme") == [{"alarme": []}]
    assert not requests(aioclient_mock, "DELETE", "/verbund/home_assistant")

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert entry.runtime_data.reporter.async_get("1") is not None


@pytest.mark.usefixtures("disable_sse")
async def test_unexpected_error_while_saying_goodbye(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test a mistake is not swallowed, Home Assistant logs it and removes the entry."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.delete(f"{VERBUND_URL}/home_assistant", exc=RuntimeError("boom"))
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_pleje_only_does_not_touch_the_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    add_pleje(hass)
    result = await open_connect(hass, aioclient_mock, {**features(), "freigaben": {"pleje": True}})
    assert CONF_FALLBACK not in suggested(result)
    aioclient_mock.post(VERBUND_URL, json=CONNECTED)
    result = await submit(hass, result, {CONF_CONNECT_PLEJE: True})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [body["app"] for body in requests(aioclient_mock, "POST", "/verbund")] == ["pleje"]
