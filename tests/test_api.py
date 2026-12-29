"""Unit tests for the async Vink API client and SSE parser."""

from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any, Self

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.api import (
    VinkApiClient,
    VinkApiError,
    VinkAuthError,
    VinkBadRequestError,
    VinkConflictError,
    VinkConnectionError,
    VinkNotFoundError,
    VinkRedirectError,
    VinkScopeError,
    VinkUnprocessableError,
    VinkWrongAppError,
)
from custom_components.vink.models import VinkConnectResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import (
    ALARM_WATER,
    ALARMS_PAYLOAD,
    API,
    API_KEY,
    BASE_URL,
    INFO_PAYLOAD,
    PLEJE_KEY,
    PLEJE_URL,
    SILENCES_PAYLOAD,
    WEBHOOK_ID,
    maintenance_payload,
    mock_standard_endpoints,
    requests,
)


@pytest.fixture
async def client(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> VinkApiClient:
    """Return a client whose address has a trailing slash."""
    return VinkApiClient(f"{BASE_URL}/", API_KEY, async_get_clientsession(hass))


async def test_read_endpoints(client: VinkApiClient, aioclient_mock: AiohttpClientMocker) -> None:
    """Test every GET endpoint, its parameters, and the bearer header."""
    mock_standard_endpoints(aioclient_mock)
    assert client.base_url == BASE_URL

    info = await client.async_get_info()
    assert info.version == "0.2.0"
    assert info.haushalt_name == "Musterhaus"
    assert info.link == "https://vink.example.net"
    assert info.bereich == "haushalt"
    assert info.funktionen.to_dict() == INFO_PAYLOAD["funktionen"]

    alarms = await client.async_get_alarms()
    # The answer of an action is what Vink sent, with nothing lost or reformatted
    assert alarms.to_dict() == {
        **ALARMS_PAYLOAD,
        "alarme": [{**item, "text": item["text"] or None} for item in ALARMS_PAYLOAD["alarme"]],
    }
    assert [alarm.id for alarm in alarms.laute] == [31, 23]
    assert aioclient_mock.mock_calls[-1][1].query == {}
    await client.async_get_alarms("alle", 30)
    assert aioclient_mock.mock_calls[-1][1].query == {"zustand": "alle", "tage": "30"}

    silences = await client.async_get_silences()
    assert silences.to_dict() == SILENCES_PAYLOAD

    assert all(
        call[3]["Authorization"] == f"Bearer {API_KEY}" for call in aioclient_mock.mock_calls
    )


@pytest.mark.parametrize("until", ["2026-12-22T03:00:00.000Z", "2026-12-22T03:00:00"])
async def test_maintenance(
    client: VinkApiClient, aioclient_mock: AiohttpClientMocker, until: str
) -> None:
    """Test the end of a maintenance is a point in time, in UTC if nothing else is said."""
    aioclient_mock.get(f"{API}/stumm", json=maintenance_payload(until))
    maintenance = (await client.async_get_silences()).wartung
    assert maintenance is not None
    assert maintenance.until == datetime(2026, 12, 22, 3, tzinfo=UTC)
    assert maintenance.to_dict() == {"bis": until, "anlass": "Umbau", "auch_kritisches": False}


async def test_write_endpoints(client: VinkApiClient, aioclient_mock: AiohttpClientMocker) -> None:
    """Test every write endpoint and the body it sends."""
    aioclient_mock.put(f"{API}/alarme", json={"feuernd": 1, "neu": 1, "behoben": 0})
    aioclient_mock.post(f"{API}/stumm", json={"id": "uuid", "bis": "2026-12-22T03:00:00.000Z"})
    aioclient_mock.delete(f"{API}/stumm/a%2Fb", json={"id": "a/b", "aufgehoben": True})
    aioclient_mock.post(f"{API}/wartung", json={"bis": "2026-12-22T03:00:00.000Z"})
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": False})
    aioclient_mock.post(f"{API}/verbund", json={"app": "vink", "gegenseitig": True})
    aioclient_mock.delete(f"{API}/verbund/home_assistant", json={})

    result = await client.async_put_alarms([{"labels": {"alertname": "Test"}}])
    assert result.to_dict() == {"feuernd": 1, "neu": 1, "behoben": 0}
    assert requests(aioclient_mock, "PUT", "/alarme") == [
        {"alarme": [{"labels": {"alertname": "Test"}}]}
    ]

    silence = await client.async_silence_alarm(23, 60, "dieser")
    assert silence.to_dict() == {"id": "uuid", "bis": "2026-12-22T03:00:00.000Z"}
    await client.async_silence_name("BatterieSchwach", 30)
    assert requests(aioclient_mock, "POST", "/stumm") == [
        {"alarm_id": 23, "minuten": 60, "umfang": "dieser"},
        {"name": "BatterieSchwach", "minuten": 30},
    ]
    # An ID cannot lead to another endpoint
    assert (await client.async_remove_silence("a/b"))["aufgehoben"] is True

    assert await client.async_start_maintenance(60) == "2026-12-22T03:00:00.000Z"
    await client.async_start_maintenance(90, reason="Umbau", include_critical=True)
    assert requests(aioclient_mock, "POST", "/wartung") == [
        {"minuten": 60, "auch_kritisches": False},
        {"minuten": 90, "auch_kritisches": True, "anlass": "Umbau"},
    ]
    assert await client.async_end_maintenance() is False

    await client.async_connect_home_assistant(link=None)
    await client.async_connect_home_assistant(
        link="http://ha", fallback_url="http://ha/hook", replace=True
    )
    connected = await client.async_connect_pleje(url=PLEJE_URL, api_key=PLEJE_KEY, reports=False)
    assert connected == VinkConnectResult(gegenseitig=True, grund=None)
    assert requests(aioclient_mock, "POST", "/verbund") == [
        {"app": "home_assistant", "link": None},
        {
            "app": "home_assistant",
            "link": "http://ha",
            "ersatz_url": "http://ha/hook",
            "ersetzen": True,
        },
        {
            "app": "pleje",
            "url": PLEJE_URL,
            "schluessel": PLEJE_KEY,
            "leihweise": True,
            "deine_url": BASE_URL,
            "melden": False,
            "ersetzen": False,
        },
    ]
    await client.async_disconnect_app("home_assistant")
    assert len(requests(aioclient_mock, "DELETE", "/verbund/home_assistant")) == 1

    # Vink refuses a request without this, also if it has no body
    assert {call[3]["Content-Type"] for call in aioclient_mock.mock_calls} == {"application/json"}


@pytest.mark.parametrize(
    ("status", "body", "expected", "message"),
    [
        (400, {"fehler": "„labels“ fehlt."}, VinkBadRequestError, "„labels“ fehlt."),
        (401, {"fehler": "Ungültiger Schlüssel"}, VinkAuthError, "Ungültiger Schlüssel"),
        (403, {"fehler": "Nur lesen"}, VinkScopeError, "Nur lesen"),
        (404, {"fehler": "Unbekannt"}, VinkNotFoundError, "Unbekannt"),
        (409, {"fehler": "Schon behoben"}, VinkConflictError, "Schon behoben"),
        (422, {"fehler": "Kein Pleje"}, VinkUnprocessableError, "Kein Pleje"),
        (300, None, VinkRedirectError, "HTTP 300"),
        (399, {"fehler": "x"}, VinkRedirectError, "HTTP 399"),
        (500, {"fehler": ""}, VinkConnectionError, "HTTP 500"),
        (503, {"fehler": "Alertmanager fehlt"}, VinkConnectionError, "Alertmanager fehlt"),
        (503, ["kaputt"], VinkConnectionError, "HTTP 503"),
    ],
)
async def test_error_mapping(
    client: VinkApiClient,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    body: Any,
    expected: type[VinkApiError],
    message: str,
) -> None:
    """Test HTTP errors map to typed exceptions with the message of the server."""
    aioclient_mock.get(f"{API}/alarme", status=status, json=body)
    with pytest.raises(expected) as err:
        await client.async_get_alarms()
    assert type(err.value) is expected
    assert err.value.message == message
    assert err.value.status == status


@pytest.mark.parametrize(
    "answer",
    [
        {"exc": aiohttp.ClientError("offline")},
        {"exc": TimeoutError()},
        {"text": "not-json"},
        {"json": ["not", "an", "object"]},
        {"json": {"alarme": []}},
        {"json": {**ALARMS_PAYLOAD, "zahlen": None}},
        {"json": {**ALARMS_PAYLOAD, "alarme": [{**ALARM_WATER, "labels": "x"}]}},
        # The numbers of an older server
        {"json": {**ALARMS_PAYLOAD, "zahlen": {"aktiv": 2, "kritisch": 1}}},
    ],
)
async def test_unusable_answers(
    client: VinkApiClient, aioclient_mock: AiohttpClientMocker, answer: dict[str, Any]
) -> None:
    """Test network errors and malformed answers all count as no connection."""
    aioclient_mock.get(f"{API}/alarme", **answer)
    with pytest.raises(VinkConnectionError) as err:
        await client.async_get_alarms()
    assert err.value.status is None
    assert API_KEY not in str(err.value)


async def test_maintenance_without_an_end(
    client: VinkApiClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a maintenance that would never end is no valid answer."""
    aioclient_mock.get(f"{API}/stumm", json=maintenance_payload("irgendwann"))
    with pytest.raises(VinkConnectionError, match="Malformed answer"):
        await client.async_get_silences()


async def test_error_page_without_json(
    client: VinkApiClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the HTML error page of a proxy."""
    aioclient_mock.get(f"{API}/alarme", status=502, text="<h1>Bad Gateway</h1>")
    with pytest.raises(VinkConnectionError, match="HTTP 502"):
        await client.async_get_alarms()


@pytest.mark.parametrize("app", ["pleje", None])
async def test_other_app_at_the_address(
    client: VinkApiClient, aioclient_mock: AiohttpClientMocker, app: str | None
) -> None:
    """Test a server that answers, but is not Vink."""
    aioclient_mock.get(f"{API}/info", json={**INFO_PAYLOAD, "app": app})
    with pytest.raises(VinkWrongAppError):
        await client.async_get_info()


async def test_optional_fields(client: VinkApiClient, aioclient_mock: AiohttpClientMocker) -> None:
    """Test everything the contract allows to be null, empty, or missing."""
    minimal = {"id": 1, "name": "A", "titel": "A", "schwere": "info", "zustand": "feuert"}
    mock_standard_endpoints(
        aioclient_mock,
        info={"app": "vink", "version": "0.2.0", "instanz_id": "x", "haushalt_name": None},
        alarme={
            "zahlen": ALARMS_PAYLOAD["zahlen"],
            "alarme": [{**minimal, "beginn": "2026-12-22T01:00:00Z", "link": None}],
        },
        stumm={"wartung": None, "stumm": [{"id": "x"}]},
    )
    info = await client.async_get_info()
    assert info.haushalt_name is None
    assert info.link is None
    assert info.bereich is None
    assert info.funktionen.ersatzweg is False

    [alarm] = (await client.async_get_alarms()).alarme
    assert alarm.text is None
    assert alarm.labels == {}
    assert alarm.stumm is False
    [silence] = (await client.async_get_silences()).stumm
    assert silence.titel is None


class _FakeSession:
    """Session whose event stream consists of the given lines."""

    def __init__(self, lines: list[bytes]) -> None:
        self.status = 200
        self.content = self._stream(lines)

    async def _stream(self, lines: list[bytes]) -> AsyncIterator[bytes]:
        for line in lines:
            yield line

    def get(self, *_args: Any, **_kwargs: Any) -> Self:
        return self

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


async def test_sse_stream_parsing() -> None:
    """Test comments, unknown fields, split and broken data, and unfinished events."""
    session = _FakeSession(
        [
            b"retry: 5000\n",
            b"\n",
            b"event: alarme\r\n",
            b"data: {}\r\n",
            b"\r\n",
            b"event:mitteilung\n",
            b'data:{"feuernd": 1,\n',
            b'data: "titel": "K\xc3\xbchlschrank"}\n',
            b"id: 3\n",
            b"\n",
            b"event: kaputt\n",
            b"data: not-json\n",
            b"\n",
            b"event: liste\n",
            b"data: [1]\n",
            b"\n",
            b"event: ohne_daten\n",
            b"\n",
            b"data: {}\n",
            b"\n",
            b": herzschlag\n",
            b"event: abgebrochen\n",
        ]
    )
    client = VinkApiClient(BASE_URL, API_KEY, session)  # type: ignore[arg-type]
    connected: list[bool] = []
    events = [
        (event.event_type, event.data)
        async for event in client.async_stream_events(on_connected=lambda: connected.append(True))
    ]
    assert connected == [True]
    assert events == [
        ("alarme", {}),
        ("mitteilung", {"feuernd": 1, "titel": "Kühlschrank"}),
        ("kaputt", {}),
        ("liste", {}),
        ("message", {}),
    ]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"exc": aiohttp.ClientError("reset")}, VinkConnectionError),
        ({"exc": TimeoutError()}, VinkConnectionError),
        ({"status": 302}, VinkRedirectError),
        ({"status": 401, "json": {"fehler": "Nein"}}, VinkAuthError),
    ],
)
async def test_sse_stream_errors(
    client: VinkApiClient,
    aioclient_mock: AiohttpClientMocker,
    answer: dict[str, Any],
    expected: type[VinkApiError],
) -> None:
    """Test the event stream raises the same errors as requests."""
    aioclient_mock.get(f"{API}/ereignisse", **answer)
    with pytest.raises(expected):
        await anext(client.async_stream_events(on_connected=lambda: None))


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.async_connect_pleje(url="http://p", api_key=PLEJE_KEY, reports=True),
        lambda client: client.async_connect_home_assistant(
            link=None, fallback_url=f"http://ha/api/webhook/{WEBHOOK_ID}"
        ),
        lambda client: client.async_get_info(),
    ],
)
async def test_secrets_are_not_logged(
    client: VinkApiClient,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    call: Callable[[VinkApiClient], Coroutine[Any, Any, Any]],
) -> None:
    """Test neither errors nor the log contain a key or the webhook."""
    aioclient_mock.post(f"{API}/verbund", exc=aiohttp.ClientError("offline"))
    aioclient_mock.get(f"{API}/info", exc=aiohttp.ClientError("offline"))
    with pytest.raises(VinkConnectionError) as err:
        await call(client)
    for secret in (API_KEY, PLEJE_KEY, WEBHOOK_ID):
        assert secret not in str(err.value)
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("Pleje antwortet nicht.", "Pleje antwortet nicht."), (" ", None), (None, None), ({}, None)],
)
async def test_why_pleje_does_not_know_vink(
    client: VinkApiClient, aioclient_mock: AiohttpClientMocker, reason: Any, expected: str | None
) -> None:
    """Test the reason is a sentence or nothing, older servers do not send one."""
    answer = {"app": "vink", "gegenseitig": False, "grund": reason}
    aioclient_mock.post(f"{API}/verbund", json=answer)
    result = await client.async_connect_pleje(url=PLEJE_URL, api_key=PLEJE_KEY, reports=True)
    assert result == VinkConnectResult(gegenseitig=False, grund=expected)
