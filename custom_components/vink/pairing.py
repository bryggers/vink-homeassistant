"""Exchange an approved Home Assistant request for an API key."""

from dataclasses import dataclass, field
import re

import aiohttp

from .const import API_TIMEOUT_SECONDS, DOMAIN

_ERRORS = {
    401: "pair_unsupported",
    403: "pair_unsupported",
    404: "pair_unsupported",
    405: "pair_unsupported",
    409: "pair_denied",
    410: "pair_expired",
    429: "pair_rate_limit",
}


class PairingError(Exception):
    """A form error without any response data."""


async def _request(
    session: aiohttp.ClientSession, url: str, *, device_code: str | None = None
) -> dict[str, object]:
    """Send only the pairing payload, never a bearer token."""
    payload = {"action": "start", "app": DOMAIN}
    if device_code is not None:
        payload = {"action": "redeem", "app": DOMAIN, "device_code": device_code}
    try:
        async with session.post(
            f"{url}/api/v1/home-assistant",
            json=payload,
            timeout=aiohttp.ClientTimeout(total=API_TIMEOUT_SECONDS),
            allow_redirects=False,
        ) as response:
            if 300 <= response.status < 400:
                raise PairingError("redirected")
            if response.status == 202 and device_code is not None:
                raise PairingError("pair_pending")
            if response.status != 200:
                raise PairingError(_ERRORS.get(response.status, "cannot_connect"))
            data = await response.json()
    except ValueError, aiohttp.ContentTypeError:
        raise PairingError("pair_invalid") from None
    except aiohttp.ClientError, TimeoutError:
        raise PairingError("cannot_connect") from None
    if not isinstance(data, dict):
        raise PairingError("pair_invalid")
    return data


@dataclass(frozen=True)
class Pairing:
    """Keep the secret code in memory for the duration of this form."""

    url: str
    user_code: str
    device_code: str = field(repr=False)

    @classmethod
    async def async_start(cls, session: aiohttp.ClientSession, url: str) -> Pairing:
        """Request a five-minute code and validate it before building a link."""
        data = await _request(session, url)
        device_code = data.get("device_code")
        user_code = data.get("user_code")
        expires_in = data.get("expires_in")
        if (
            not isinstance(device_code, str)
            or not re.fullmatch("[0-9a-f]{64}", device_code)
            or not isinstance(user_code, str)
            or not re.fullmatch("[0-9]{6}", user_code)
            or not isinstance(expires_in, int)
            or expires_in != 300
        ):
            raise PairingError("pair_invalid")
        return cls(url, user_code, device_code)

    async def async_redeem(self, session: aiohttp.ClientSession) -> str:
        """Return the approved key for the usual instance and permission checks."""
        data = await _request(session, self.url, device_code=self.device_code)
        key = data.get("api_key")
        if not isinstance(key, str) or not re.fullmatch(f"{DOMAIN}_[a-zA-Z0-9_-]+", key):
            raise PairingError("pair_invalid")
        return key
