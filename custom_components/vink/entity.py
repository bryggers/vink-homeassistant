"""Device and base entity class for the Vink integration."""

from homeassistant.const import CONF_URL
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import VinkCoordinator
from .data import VinkConfigEntry
from .helpers import is_loopback, normalize_url
from .models import VinkInfo


def instance_name(info: VinkInfo) -> str:
    """Return a human-friendly name for a Vink instance."""
    if info.haushalt_name:
        return f"Vink ({info.haushalt_name})"
    return "Vink"


def device_info(entry: VinkConfigEntry, info: VinkInfo | None) -> DeviceInfo:
    """Return the service device that represents a Vink instance.

    Without the info, because Vink does not answer yet, what is already known about
    the device stays as it is.
    """
    identifiers = {(DOMAIN, str(entry.unique_id))}
    if info is None:
        return DeviceInfo(
            identifiers=identifiers, name=entry.title, entry_type=DeviceEntryType.SERVICE
        )
    # Without its public address, Vink names localhost
    link = normalize_url(info.link or "")
    return DeviceInfo(
        identifiers=identifiers,
        name=instance_name(info),
        manufacturer=MANUFACTURER,
        model="Vink",
        sw_version=info.version,
        configuration_url=link if link and not is_loopback(link) else str(entry.data[CONF_URL]),
        entry_type=DeviceEntryType.SERVICE,
    )


class VinkEntity(CoordinatorEntity[VinkCoordinator]):
    """Base entity representing a feature of a Vink instance."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: VinkCoordinator, description: EntityDescription) -> None:
        """Initialize the Vink entity."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        data = coordinator.data_or_none
        self._attr_device_info = device_info(entry, data.info if data is not None else None)
