"""Alarms Home Assistant reports to Vink, and where they lead."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .const import (
    ANNOTATION_DESCRIPTION,
    ANNOTATION_HOME_ASSISTANT,
    ANNOTATION_SUMMARY,
    LABEL_NAME,
    LABEL_SEVERITY,
    LABEL_SOURCE,
    SOURCE_HOME_ASSISTANT,
)
from .helpers import browser_url

# Source and ID, which together tell the alarms of this Home Assistant apart
type AlarmKey = tuple[str, str]

PATH_REPAIRS = "/config/repairs"


@dataclass(frozen=True, slots=True)
class ReportedAlarm:
    """An alarm that is firing in Home Assistant."""

    source: str
    id: str
    # Vink identifies an alarm by its labels, so nothing that changes belongs there
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: datetime
    expires_at: datetime | None = None
    # Entities that caused the alarm, if they decide about its end
    entity_ids: tuple[str, ...] = ()

    @property
    def key(self) -> AlarmKey:
        """Return what tells this alarm apart from all others."""
        return self.source, self.id

    @property
    def name(self) -> str:
        """Return the name, which alarms of the same kind share."""
        return self.labels[LABEL_NAME]

    @property
    def severity(self) -> str:
        """Return how bad it is."""
        return self.labels[LABEL_SEVERITY]

    @property
    def summary(self) -> str:
        """Return the title, which alarms with the same name share."""
        return self.annotations[ANNOTATION_SUMMARY]

    @property
    def description(self) -> str:
        """Return what exactly is wrong."""
        return self.annotations[ANNOTATION_DESCRIPTION]

    def to_payload(self) -> dict[str, Any]:
        """Return the alarm as PUT /api/v1/alarme expects it."""
        starts_at = self.starts_at.astimezone(UTC).isoformat(timespec="milliseconds")
        return {
            "labels": self.labels,
            "annotations": self.annotations,
            "startsAt": starts_at.replace("+00:00", "Z"),
        }

    def to_dict(self) -> dict[str, Any]:
        """Return the alarm for the storage."""
        return {
            "source": self.source,
            "id": self.id,
            "labels": self.labels,
            "annotations": self.annotations,
            "starts_at": self.starts_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "entity_ids": list(self.entity_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReportedAlarm:
        """Return an alarm from the storage."""
        expires_at = data["expires_at"]
        return cls(
            source=data["source"],
            id=data["id"],
            labels=dict(data["labels"]),
            annotations=dict(data["annotations"]),
            starts_at=datetime.fromisoformat(data["starts_at"]),
            expires_at=datetime.fromisoformat(expires_at) if expires_at else None,
            entity_ids=tuple(data["entity_ids"]),
        )


def make_labels(name: str, severity: str, identity: dict[str, str]) -> dict[str, str]:
    """Return the labels that identify an alarm."""
    return {
        LABEL_NAME: name,
        LABEL_SEVERITY: severity,
        LABEL_SOURCE: SOURCE_HOME_ASSISTANT,
        **identity,
    }


@callback
def async_make_annotations(
    hass: HomeAssistant, summary: str, description: str, path: str | None = None
) -> dict[str, str]:
    """Return what people read, with a link into Home Assistant if there is one."""
    annotations = {ANNOTATION_SUMMARY: summary, ANNOTATION_DESCRIPTION: description}
    if path is not None and (base_url := browser_url(hass)) is not None:
        annotations[ANNOTATION_HOME_ASSISTANT] = f"{base_url}{path}"
    return annotations


def device_path(device_id: str) -> str:
    """Return the page of a device."""
    return f"/config/devices/device/{device_id}"


@callback
def async_entity_path(hass: HomeAssistant, entity_id: str) -> str:
    """Return the page of the device behind an entity, or else of the entity itself."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None and entry.device_id is not None:
        return device_path(entry.device_id)
    return f"/config/entities?more-info-entity-id={entity_id}"


def integration_path(domain: str, entry_id: str) -> str:
    """Return the page of an integration, at the entry in question."""
    return f"/config/integrations/integration/{domain}#config_entry={entry_id}"


@callback
def _async_with_area(hass: HomeAssistant, name: str, area_id: str | None) -> str:
    """Return a name that says where something is, unless it already does."""
    area = ar.async_get(hass).async_get_area(area_id) if area_id is not None else None
    if area is None or area.name.casefold() in name.casefold():
        return name
    return f"{name} ({area.name})"


@callback
def async_device_name(hass: HomeAssistant, device: dr.AnyDeviceEntry) -> str:
    """Return what people call a device, and where it is."""
    name = device.name_by_user or device.name or device.id
    return _async_with_area(hass, name, dr.async_get_effective_area_id(hass, device))


@callback
def async_entity_name(hass: HomeAssistant, state: State) -> str:
    """Return what people call an entity, and where it is."""
    entry = er.async_get(hass).async_get(state.entity_id)
    area_id = er.async_get_effective_area_id(hass, entry) if entry is not None else None
    return _async_with_area(hass, state.name, area_id)
