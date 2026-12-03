"""Typed runtime data stored on the config entry while it is loaded."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:
    from .connection import ValveConnectionManager
    from .discovery import ValveDiscoveryManager
    from .extended import ValveExtendedData
    from .maintenance import ValveMaintenance


@dataclass(slots=True)
class ChandlerRuntimeData:
    """Managers owned by one loaded entry; Home Assistant drops it on unload."""

    discovery_device_id: str
    discovery_manager: ValveDiscoveryManager
    connection_manager: ValveConnectionManager
    maintenance: ValveMaintenance
    extended: ValveExtendedData


type ChandlerConfigEntry = ConfigEntry[ChandlerRuntimeData]
