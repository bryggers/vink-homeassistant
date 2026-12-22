"""Small helpers shared by the Vink modules."""

from datetime import timedelta
from math import ceil
from urllib.parse import urlparse

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError, get_url


def normalize_url(raw_url: str) -> str | None:
    """Return a base URL without trailing slash, or None if it is not http(s)."""
    cleaned = raw_url.strip().rstrip("/")
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return cleaned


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
