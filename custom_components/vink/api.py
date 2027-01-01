"""Async HTTP and SSE client for the Vink API v1."""

from collections.abc import AsyncIterator, Callable
import json
import logging
from typing import Any
from urllib.parse import quote

import aiohttp

from .const import (
    API_TIMEOUT_SECONDS,
    APP_HOME_ASSISTANT,
    APP_PLEJE,
    APP_VINK,
    CONNECT_TIMEOUT_SECONDS,
    SSE_HEARTBEAT_TIMEOUT,
)
from .models import (
    VinkAlarms,
    VinkConnectResult,
    VinkInfo,
    VinkReportResult,
    VinkSilenceResult,
    VinkSilences,
    VinkSseEvent,
)

_LOGGER = logging.getLogger(__name__)


class VinkApiError(Exception):
    """Base exception for Vink API errors."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        """Keep the message of the server and the HTTP status."""
        super().__init__(message)
        self.status = status
        self.message = message


class VinkConnectionError(VinkApiError):
    """Raised when Vink cannot be reached or gives an unexpected answer."""


class VinkRedirectError(VinkConnectionError):
    """Raised when the address leads to another one.

    Nothing follows it there: aiohttp drops the API key on the way, and the answer
    would be that the key is wrong.
    """


class VinkWrongAppError(VinkConnectionError):
    """Raised when something else than Vink answers at the address."""


class VinkAuthError(VinkApiError):
    """Raised on HTTP 401 when the API key is missing, invalid, or revoked."""


class VinkScopeError(VinkAuthError):
    """Raised on HTTP 403 for a missing scope or individual permission."""


class VinkBadRequestError(VinkApiError):
    """Raised on HTTP 400 when input validation fails."""


class VinkNotFoundError(VinkApiError):
    """Raised on HTTP 404 when a resource does not exist."""


class VinkConflictError(VinkApiError):
    """Raised on HTTP 409 when something is not possible right now."""


class VinkUnprocessableError(VinkApiError):
    """Raised on HTTP 422 when Vink does not find the other app at its address."""


_ERRORS: dict[int, type[VinkApiError]] = {
    400: VinkBadRequestError,
    401: VinkAuthError,
    403: VinkScopeError,
    404: VinkNotFoundError,
    409: VinkConflictError,
    422: VinkUnprocessableError,
}


class VinkApiClient:
    """Async client for Vink API v1 using an injected aiohttp ClientSession."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        session: aiohttp.ClientSession,
    ) -> None:
        """Initialize the client."""
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._session = session

    @property
    def base_url(self) -> str:
        """Return the normalized base URL."""
        return self._base_url

    def _headers(self, accept: str = "application/json") -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}", "Accept": accept}

    @staticmethod
    async def _raise_for_status(response: aiohttp.ClientResponse) -> None:
        """Raise the matching error with the message Vink sent."""
        if 200 <= response.status < 300:
            return
        message = f"HTTP {response.status}"
        if 300 <= response.status < 400:
            raise VinkRedirectError(message, status=response.status)
        try:
            payload = await response.json(content_type=None)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("fehler"), str):
            message = payload["fehler"] or message
        raise _ERRORS.get(response.status, VinkConnectionError)(message, status=response.status)

    async def _request[T](
        self,
        method: str,
        path: str,
        parse: Callable[[dict[str, Any]], T],
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = API_TIMEOUT_SECONDS,  # noqa: ASYNC109
    ) -> T:
        """Send a request to /api/v1 and parse the JSON object in the answer."""
        headers = self._headers()
        if method != "GET":
            # Without a type, Vink takes even a request without a body for a form
            # that another website has sent, and refuses it
            headers["Content-Type"] = "application/json"
        try:
            async with self._session.request(
                method,
                f"{self._base_url}/api/v1{path}",
                headers=headers,
                params=params,
                json=json_body,
                timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=False,
            ) as response:
                await self._raise_for_status(response)
                data = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise VinkConnectionError(
                f"Error communicating with Vink: {err or type(err).__name__}"
            ) from err
        except ValueError as err:
            raise VinkConnectionError(f"Invalid JSON from Vink at {path}") from err

        if not isinstance(data, dict):
            raise VinkConnectionError(f"Unexpected non-object JSON from Vink at {path}")
        try:
            return parse(data)
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise VinkConnectionError(f"Malformed answer from Vink at {path}: {err!r}") from err

    async def async_get_info(self) -> VinkInfo:
        """Fetch instance metadata via GET /api/v1/info."""

        def _parse(data: dict[str, Any]) -> VinkInfo:
            if data.get("app") != APP_VINK:
                raise VinkWrongAppError("The server at this address is not Vink")
            return VinkInfo.from_dict(data)

        return await self._request("GET", "/info", _parse)

    async def async_get_alarms(
        self, state: str | None = None, days: int | None = None
    ) -> VinkAlarms:
        """Fetch alarms via GET /api/v1/alarme, only firing ones without a state."""
        params = {}
        if state is not None:
            params["zustand"] = state
        if days is not None:
            params["tage"] = str(days)
        return await self._request("GET", "/alarme", VinkAlarms.from_dict, params=params or None)

    async def async_put_alarms(self, alarms: list[dict[str, Any]]) -> VinkReportResult:
        """Report all own alarms via PUT /api/v1/alarme, missing ones count as resolved."""
        return await self._request(
            "PUT", "/alarme", VinkReportResult.from_dict, json_body={"alarme": alarms}
        )

    async def async_get_silences(self) -> VinkSilences:
        """Fetch silences and the running maintenance via GET /api/v1/stumm."""
        return await self._request("GET", "/stumm", VinkSilences.from_dict)

    async def async_silence_alarm(
        self, alarm_id: int, minutes: int, scope: str
    ) -> VinkSilenceResult:
        """Silence an alarm, or all of its kind, via POST /api/v1/stumm."""
        return await self._request(
            "POST",
            "/stumm",
            VinkSilenceResult.from_dict,
            json_body={"alarm_id": alarm_id, "minuten": minutes, "umfang": scope},
        )

    async def async_silence_name(self, name: str, minutes: int) -> VinkSilenceResult:
        """Silence all alarms with a name via POST /api/v1/stumm, firing or not."""
        return await self._request(
            "POST",
            "/stumm",
            VinkSilenceResult.from_dict,
            json_body={"name": name, "minuten": minutes},
        )

    async def async_remove_silence(self, silence_id: str) -> dict[str, Any]:
        """End a silence early via DELETE /api/v1/stumm/{id}."""
        return await self._request("DELETE", f"/stumm/{quote(silence_id, safe='')}", dict)

    async def async_start_maintenance(
        self, minutes: int, *, reason: str | None = None, include_critical: bool = False
    ) -> str:
        """Silence everything via POST /api/v1/wartung and return when that ends."""
        payload: dict[str, Any] = {"minuten": minutes, "auch_kritisches": include_critical}
        if reason is not None:
            payload["anlass"] = reason
        return await self._request(
            "POST", "/wartung", lambda data: str(data["bis"]), json_body=payload
        )

    async def async_end_maintenance(self) -> bool:
        """End the maintenance via DELETE /api/v1/wartung, return whether one was running."""
        return await self._request("DELETE", "/wartung", lambda data: bool(data["beendet"]))

    async def async_connect_home_assistant(
        self, *, link: str | None, fallback_url: str | None = None, replace: bool = False
    ) -> None:
        """Introduce this Home Assistant via POST /api/v1/verbund.

        Vink sends alarms to the fallback address while it reaches no phone.
        """
        payload: dict[str, Any] = {"app": APP_HOME_ASSISTANT, "link": link}
        if fallback_url is not None:
            payload |= {"ersatz_url": fallback_url, "ersetzen": replace}
        await self._request(
            "POST", "/verbund", dict, json_body=payload, timeout=CONNECT_TIMEOUT_SECONDS
        )

    async def async_connect_pleje(
        self, *, url: str, api_key: str, reports: bool, replace: bool = False
    ) -> VinkConnectResult:
        """Introduce Pleje via POST /api/v1/verbund with a borrowed key."""
        return await self._request(
            "POST",
            "/verbund",
            VinkConnectResult.from_dict,
            json_body={
                "app": APP_PLEJE,
                "url": url,
                "schluessel": api_key,
                "leihweise": True,
                "deine_url": self._base_url,
                "melden": reports,
                "ersetzen": replace,
            },
            timeout=CONNECT_TIMEOUT_SECONDS,
        )

    async def async_disconnect_app(self, app: str) -> None:
        """Forget another app via DELETE /api/v1/verbund/{app}."""
        await self._request("DELETE", f"/verbund/{app}", dict)

    async def async_stream_events(
        self, *, on_connected: Callable[[], None]
    ) -> AsyncIterator[VinkSseEvent]:
        """Subscribe to GET /api/v1/ereignisse and yield parsed SSE events."""
        timeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=API_TIMEOUT_SECONDS,
            sock_read=SSE_HEARTBEAT_TIMEOUT,
        )
        try:
            async with self._session.get(
                f"{self._base_url}/api/v1/ereignisse",
                headers={**self._headers("text/event-stream"), "Cache-Control": "no-cache"},
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                await self._raise_for_status(response)
                on_connected()
                event_name = "message"
                data_lines: list[str] = []

                async for raw_line in response.content:
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not line:
                        if data_lines:
                            yield VinkSseEvent(event_name, _parse_event(event_name, data_lines))
                        event_name = "message"
                        data_lines = []
                        continue

                    # A line starting with a colon is a comment, such as the heartbeat
                    name, _, value = line.partition(":")
                    if name == "event":
                        event_name = value.removeprefix(" ")
                    elif name == "data":
                        data_lines.append(value.removeprefix(" "))
        except (aiohttp.ClientError, TimeoutError) as err:
            raise VinkConnectionError(f"SSE connection lost: {err or type(err).__name__}") from err


def _parse_event(event_name: str, data_lines: list[str]) -> dict[str, Any]:
    """Return the JSON object of an event, or an empty one if it is broken."""
    try:
        payload = json.loads("\n".join(data_lines))
    except ValueError:
        _LOGGER.debug("Ignoring payload of Vink event %s, it is not JSON", event_name)
        return {}
    return payload if isinstance(payload, dict) else {}
