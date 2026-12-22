"""Runtime data of a Vink config entry."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:
    from .coordinator import VinkCoordinator
    from .reporter import VinkReporter

type VinkConfigEntry = ConfigEntry[VinkRuntimeData]


@dataclass(frozen=True, slots=True)
class VinkRuntimeData:
    """What belongs to an entry while it is loaded."""

    # Vink → Home Assistant
    coordinator: VinkCoordinator
    # Home Assistant → Vink
    reporter: VinkReporter
