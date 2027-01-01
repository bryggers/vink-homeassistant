"""Small helpers shared by the Vink modules."""

from datetime import timedelta
from ipaddress import ip_address
from math import ceil
import re
from urllib.parse import urlparse

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError, get_url


def normalize_url(raw_url: str) -> str | None:
    """Return a base URL without trailing slash, or None if it is not http(s)."""
    try:
        parsed = urlparse(raw_url.strip())
        port = parsed.port
    except ValueError:
        return None
    # The origin also appears in a Markdown link. Reject credentials and delimiters.
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or port == 0
        or not re.fullmatch(r"(?:[\w.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?", parsed.netloc)
    ):
        return None
    # Vink lives at the root, but people copy the address of a page
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def is_loopback(url: str) -> bool:
    """Return whether an address only works on the machine it belongs to."""
    host = urlparse(url).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")


@callback
def browser_url(hass: HomeAssistant) -> str | None:
    """Return the address at which people open this Home Assistant, if it knows it."""
    try:
        return get_url(hass, prefer_external=True)
    except NoURLAvailableError:
        return None


@callback
def internal_url(hass: HomeAssistant) -> str | None:
    """Return the address at which a server nearby reaches this Home Assistant."""
    try:
        return get_url(hass, prefer_external=False, allow_cloud=False)
    except NoURLAvailableError:
        return None


def whole_minutes(duration: timedelta) -> int:
    """Return a duration in minutes, rounded up."""
    return ceil(duration.total_seconds() / 60)
