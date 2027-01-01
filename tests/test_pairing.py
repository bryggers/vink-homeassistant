"""Pair an existing Vink server by confirming a number in the app."""

from typing import Any
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import CONF_FALLBACK, DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import API_KEY, BASE_URL, INFO_PAYLOAD, INSTANCE_ID

ENDPOINT = f"{BASE_URL}/api/v1/home-assistant"
DEVICE_CODE = "ab" * 32
START = {"device_code": DEVICE_CODE, "user_code": "012345", "expires_in": 300}


async def start(hass: HomeAssistant, **data: str) -> dict[str, Any]:
    """Submit the address form."""
    flows = hass.config_entries.flow
    form = await flows.async_init(DOMAIN, context={"source": SOURCE_USER})
    return dict(await flows.async_configure(form["flow_id"], {CONF_URL: BASE_URL, **data}))


async def test_pairing(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Only the public number reaches the form. Waiting does not start over."""
    flows = hass.config_entries.flow
    aioclient_mock.post(ENDPOINT, json=START)
    form = await start(hass, url=f"{BASE_URL}/page?token=private")
    assert form["step_id"] == "pair"
    assert form["description_placeholders"] == {
        "user_code": "012345",
        "url": f"{BASE_URL}/home-assistant?code=012345",
    }
    assert DEVICE_CODE not in str(form)
    assert "private" not in str(form)
    method, url, body, headers = aioclient_mock.mock_calls[0]
    assert (method, str(url), body) == ("POST", ENDPOINT, {"action": "start", "app": DOMAIN})
    assert "Authorization" not in (headers or {})

    aioclient_mock.clear_requests()
    aioclient_mock.post(ENDPOINT, status=202)
    pending = await flows.async_configure(form["flow_id"], {})
    assert pending["step_id"] == "pair"
    assert pending["errors"] == {"base": "pair_pending"}
    assert pending["description_placeholders"] == form["description_placeholders"]
    assert DEVICE_CODE not in str(pending)

    aioclient_mock.clear_requests()
    aioclient_mock.post(ENDPOINT, json={"api_key": API_KEY})
    aioclient_mock.get(f"{BASE_URL}/api/v1/info", json=INFO_PAYLOAD)
    aioclient_mock.post(f"{BASE_URL}/api/v1/verbund", json={"app": "vink"})
    with patch("custom_components.vink.async_setup_entry", return_value=True):
        result = await flows.async_configure(form["flow_id"], {})
        assert result["step_id"] == "connect"
        result = await flows.async_configure(form["flow_id"], {CONF_FALLBACK: False})
    method, url, body, headers = aioclient_mock.mock_calls[0]
    assert (method, str(url), body) == (
        "POST",
        ENDPOINT,
        {"action": "redeem", "app": DOMAIN, "device_code": DEVICE_CODE},
    )
    assert "Authorization" not in (headers or {})
    assert aioclient_mock.mock_calls[1][3]["Authorization"] == f"Bearer {API_KEY}"
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == INSTANCE_ID
    assert result["data"] == {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY}


@pytest.mark.parametrize("before_start", [True, False])
async def test_duplicate(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    before_start: bool,
) -> None:
    """An entry added while waiting also prevents issuing another key."""
    if before_start:
        mock_config_entry.add_to_hass(hass)
        result = await start(hass, url=f"{BASE_URL}/")
    else:
        aioclient_mock.post(ENDPOINT, json=START)
        form = await start(hass)
        aioclient_mock.clear_requests()
        mock_config_entry.add_to_hass(hass)
        result = dict(await hass.config_entries.flow.async_configure(form["flow_id"], {}))
    assert result["reason"] == "already_configured"
    assert not aioclient_mock.mock_calls


@pytest.mark.parametrize("url", ["http://user:secret@host", "http://host:99999", "http://bad)host"])
async def test_invalid_address(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url: str
) -> None:
    """Never use embedded credentials or an invalid host for a link or a request."""
    result = await start(hass, url=url)
    assert result["errors"] == {CONF_URL: "invalid_url"}
    assert not aioclient_mock.mock_calls
    assert all(not field.description for field in result["data_schema"].schema)


@pytest.mark.parametrize(
    ("response", "error"),
    [
        ({"status": 301}, "redirected"),
        *[({"status": status}, "pair_unsupported") for status in (401, 403, 404, 405)],
        ({"status": 429}, "pair_rate_limit"),
        ({"status": 500}, "cannot_connect"),
        ({"exc": TimeoutError()}, "cannot_connect"),
        ({"text": "<html>"}, "pair_invalid"),
        ({"json": []}, "pair_invalid"),
        ({"json": {**START, "device_code": "A" * 64}}, "pair_invalid"),
        ({"json": {**START, "device_code": None}}, "pair_invalid"),
        ({"json": {**START, "user_code": 123456}}, "pair_invalid"),
        ({"json": {**START, "user_code": "12345&"}}, "pair_invalid"),
        ({"json": {**START, "expires_in": True}}, "pair_invalid"),
    ],
)
async def test_start_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, response: dict[str, Any], error: str
) -> None:
    """Offer manual entry again if the app cannot provide a valid challenge."""
    aioclient_mock.post(ENDPOINT, **response)
    result = await start(hass, api_key="   ")
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert DEVICE_CODE not in str(result)


@pytest.mark.parametrize(
    ("response", "error"),
    [
        ({"status": 410}, "pair_expired"),
        ({"status": 409}, "pair_denied"),
        ({"status": 404}, "pair_unsupported"),
        ({"json": {"api_key": "other_key"}}, "pair_invalid"),
        ({"json": {"api_key": API_KEY + "\n"}}, "pair_invalid"),
        ({"json": {"api_key": None}}, "pair_invalid"),
        ({"json": {"api_key": API_KEY}}, "invalid_auth"),
    ],
)
async def test_redeem_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, response: dict[str, Any], error: str
) -> None:
    """A rejected key is never suggested when the form reopens."""
    aioclient_mock.post(ENDPOINT, json=START)
    form = await start(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.post(ENDPOINT, **response)
    if error == "invalid_auth":
        aioclient_mock.get(f"{BASE_URL}/api/v1/info", status=401)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert result["data_schema"] is not None
    assert {
        str(k): k.description["suggested_value"]
        for k in result["data_schema"].schema
        if k.description
    } == {CONF_URL: BASE_URL}
    assert DEVICE_CODE not in str(result)
    assert API_KEY not in str(result)


@pytest.mark.usefixtures("socket_enabled")
async def test_redeem_does_not_follow_redirect(hass: HomeAssistant) -> None:
    """A 307 must never forward the secret to another address."""
    paths: list[str] = []

    async def answer(request: web.Request) -> web.Response:
        paths.append(request.path_qs)
        if request.path == "/elsewhere":
            return web.Response(status=410)
        if (await request.json())["action"] == "start":
            return web.json_response(START)
        raise web.HTTPTemporaryRedirect("/elsewhere")

    app = web.Application()
    app.router.add_post("/api/v1/home-assistant", answer)
    app.router.add_post("/elsewhere", answer)
    async with TestServer(app) as server:
        form = await start(hass, url=str(server.make_url("/")))
        result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert paths == ["/api/v1/home-assistant"] * 2
    assert result["errors"] == {"base": "redirected"}


async def test_manual_retry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, caplog: pytest.LogCaptureFixture
) -> None:
    """An old server still accepts manual setup and errors cannot expose a key."""
    aioclient_mock.post(ENDPOINT, status=405)
    form = await start(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE_URL}/api/v1/info", exc=RuntimeError(API_KEY))
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_URL: BASE_URL, CONF_API_KEY: API_KEY}
    )
    assert result["errors"] == {"base": "unknown"}
    assert API_KEY not in caplog.text
    assert result["data_schema"] is not None
    assert all(not k.description for k in result["data_schema"].schema if k == CONF_API_KEY)


async def test_approval_without_connection_grants(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(ENDPOINT, json=START)
    form = await start(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.post(ENDPOINT, json={"api_key": API_KEY})
    aioclient_mock.get(
        f"{BASE_URL}/api/v1/info", json={**INFO_PAYLOAD, "freigaben": {"melden": True}}
    )
    with patch("custom_components.vink.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["permissions"] == {"melden": True}
    assert [url.path for _, url, _, _ in aioclient_mock.mock_calls] == [
        "/api/v1/home-assistant",
        "/api/v1/info",
    ]
