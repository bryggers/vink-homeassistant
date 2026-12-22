"""Translate API errors into Home Assistant exceptions."""

from collections.abc import Iterator
from contextlib import contextmanager

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .api import (
    VinkApiError,
    VinkAuthError,
    VinkBadRequestError,
    VinkConflictError,
    VinkConnectionError,
    VinkNotFoundError,
    VinkScopeError,
)
from .const import DOMAIN


def error_translation(err: VinkApiError) -> tuple[str, dict[str, str] | None]:
    """Return translation key and placeholders for an API error."""
    if isinstance(err, VinkScopeError):
        return "insufficient_scope", None
    if isinstance(err, VinkAuthError):
        return "invalid_auth", None
    if isinstance(err, VinkConnectionError) and err.status is None:
        return "cannot_connect", None
    # Vink explains in its own words why it refused the request
    return "api_error", {"error": err.message}


def to_ha_error(err: VinkApiError) -> HomeAssistantError:
    """Return the translated exception for an API error."""
    key, placeholders = error_translation(err)
    refused = isinstance(err, VinkBadRequestError | VinkNotFoundError | VinkConflictError)
    return (ServiceValidationError if refused else HomeAssistantError)(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


@contextmanager
def translated_errors() -> Iterator[None]:
    """Raise API errors inside the block as translated Home Assistant exceptions."""
    try:
        yield
    except VinkApiError as err:
        raise to_ha_error(err) from err
