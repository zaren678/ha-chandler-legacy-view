"""Diagnostics download for Chandler Legacy View."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .connection import ValveConnection
from .const import CONF_DEFAULT_PASSCODE, CONF_DEVICE_PASSCODES
from .models import ValveAdvertisement
from .preferences import VALVE_PREFERENCES
from .runtime import ChandlerConfigEntry, ChandlerRuntimeData

# Passcodes authorize valve commands. Addresses and serial numbers identify a
# household's equipment, so they are replaced or omitted below.
TO_REDACT = {CONF_DEFAULT_PASSCODE, CONF_DEVICE_PASSCODES}

# Decoded advertisement fields. Raw manufacturer bytes and the session
# counter used for authentication are left out.
_ADVERTISEMENT_FIELDS = (
    "name", "rssi", "model", "firmware_major", "firmware_minor", "firmware_version",
    "valve_type", "valve_type_full", "valve_series_version", "is_twin_valve",
    "is_400_series", "is_clack_valve", "clack_firmware_version", "bootloader_version",
    "radio_protocol_version", "valve_status", "valve_error", "valve_error_raw",
    "salt_sensor_status", "water_status", "bypass_status", "authentication_required",
    "has_connection_counter", "valve_data_parsed", "manufacturer_data_complete",
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ChandlerConfigEntry
) -> dict[str, Any]:
    """Describe the entry settings and each tracked valve's protocol and state.

    Valves are labeled valve_1, valve_2, ... in address order, and every
    occurrence of an address is replaced by its label. Passcodes are
    redacted; serial numbers, raw advertisement bytes, and session counters
    are omitted. Reading diagnostics sends nothing to the valves and does not
    start monitoring.
    """

    runtime = entry.runtime_data
    connections = {
        connection.address: connection
        for connection in list(runtime.connection_manager.get_connections())
    }
    discovered = runtime.discovery_manager.devices
    configured: set[str] = set()
    for key in (CONF_DEVICE_PASSCODES, VALVE_PREFERENCES):
        if isinstance(values := entry.options.get(key), dict):
            configured.update(values)
    addresses = sorted(set(connections) | set(discovered) | configured)
    labels = {address: f"valve_{index}" for index, address in enumerate(addresses, 1)}

    diagnostics = {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "valves": {
            labels[address]: _valve(
                runtime, address, connections.get(address), discovered.get(address)
            )
            for address in addresses
            if address in connections or address in discovered
        },
    }
    return _replace_addresses(diagnostics, labels)


def _valve(
    runtime: ChandlerRuntimeData,
    address: str,
    connection: ValveConnection | None,
    discovered: ValveAdvertisement | None,
) -> dict[str, Any]:
    advertisement = discovered or (connection.latest_advertisement if connection else None)
    result: dict[str, Any] = {"discovery_available": discovered is not None}
    if advertisement is not None:
        result["advertisement"] = {
            name: getattr(advertisement, name) for name in _ADVERTISEMENT_FIELDS
        }
    if connection is not None:
        dashboard = connection.dashboard_data
        result["connection"] = {
            "available": connection.available,
            "last_success": connection.last_success,
            "authentication_lockout": connection.authentication_lockout,
            "cleanup_pending": connection.cleanup_pending,
            "persistent_connection_enabled": connection.persistent_connection_enabled,
            "persistent_poll_interval": connection.persistent_poll_interval,
            "on_demand_poll_interval": connection.on_demand_poll_interval,
            "serial_number_known": connection.serial_number is not None,
            "capabilities": asdict(connection.entity_capabilities),
            "dashboard": asdict(dashboard) if dashboard is not None else None,
        }
    if (maintenance := runtime.maintenance.existing_state(address)) is not None:
        result["maintenance"] = {
            "monitoring_started": maintenance.monitoring_started,
            "recovery_required": maintenance.recovery_required,
            "recovery_since": maintenance.recovery_since,
            "last_clock_sync": maintenance.last_clock_sync,
        }
    if (extended := runtime.extended.existing_state(address)) is not None:
        result["extended"] = {
            "advanced_settings": asdict(extended.advanced) if extended.advanced else None,
            "history": asdict(extended.history) if extended.history else None,
            "history_updated": extended.history_updated,
        }
    return result


def _replace_addresses(value: Any, labels: dict[str, str]) -> Any:
    """Replace every address in keys and strings, however the data nests it."""

    if isinstance(value, dict):
        return {
            _replace_addresses(key, labels): _replace_addresses(item, labels)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_replace_addresses(item, labels) for item in value]
    if isinstance(value, str):
        for address, label in labels.items():
            value = value.replace(address, label)
    return value
