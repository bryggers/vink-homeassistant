"""Repair issues helpers for the Vink integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, REPAIR_AUTH_FAILED_PREFIX, REPAIR_UNREACHABLE_PREFIX


def auth_issue_id(entry_id: str) -> str:
    """Return the repair issue ID for authentication failures."""
    return f"{REPAIR_AUTH_FAILED_PREFIX}{entry_id}"


def unreachable_issue_id(entry_id: str) -> str:
    """Return the repair issue ID for unreachable instance failures."""
    return f"{REPAIR_UNREACHABLE_PREFIX}{entry_id}"


def _create_issue(
    hass: HomeAssistant,
    entry: ConfigEntry,
    issue_id: str,
    translation_key: str,
    severity: ir.IssueSeverity,
) -> None:
    """Create or update a repair issue that names the instance."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=False,
        severity=severity,
        translation_key=translation_key,
        translation_placeholders={
            "name": entry.title,
            "url": str(entry.data.get(CONF_URL, "")),
        },
    )


def create_auth_issue(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    insufficient_scope: bool = False,
) -> None:
    """Create or update a repair issue for a rejected API key."""
    _create_issue(
        hass,
        entry,
        auth_issue_id(entry.entry_id),
        "auth_failed_scope" if insufficient_scope else "auth_failed",
        ir.IssueSeverity.ERROR,
    )


def create_unreachable_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Create or update a repair issue when Vink is unreachable."""
    _create_issue(
        hass,
        entry,
        unreachable_issue_id(entry.entry_id),
        "instance_unreachable",
        ir.IssueSeverity.WARNING,
    )


def clear_entry_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Remove all repair issues associated with a config entry."""
    ir.async_delete_issue(hass, DOMAIN, auth_issue_id(entry_id))
    ir.async_delete_issue(hass, DOMAIN, unreachable_issue_id(entry_id))
