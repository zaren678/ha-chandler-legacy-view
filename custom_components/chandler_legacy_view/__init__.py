"""The Chandler Legacy View integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DEFAULT_PASSCODE,
    CONF_DEVICE_PASSCODES,
    DATA_BLUETOOTH_OWNERS,
    DEFAULT_MANUFACTURER,
    DEFAULT_VALVE_PASSCODE,
    DISCOVERY_DEVICE_MODEL,
    DISCOVERY_DEVICE_NAME,
    DISCOVERY_VIA_DEVICE_ID,
    DOMAIN,
    PLATFORMS,
)
from .connection import ValveConnectionManager
from .discovery import ValveDiscoveryManager
from .extended import ValveExtendedData
from .maintenance import ValveMaintenance
from .runtime import ChandlerConfigEntry, ChandlerRuntimeData

_LOGGER = logging.getLogger(__name__)

# Set up from the UI only; a YAML entry is reported instead of ignored.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Accept setup; valves are configured through a UI config entry."""

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ChandlerConfigEntry) -> bool:
    """Set up discovery, polling, and entities for a UI config entry.

    Raise ConfigEntryNotReady while this entry's previous Bluetooth owner is
    quarantined. Setup can retry after confirmed cleanup instead of opening
    a replacement connection over unfinished external work.
    """

    pending = [
        owner.address for owner in hass.data.get(DATA_BLUETOOTH_OWNERS, {}).values()
        if owner.config_entry_id == entry.entry_id and owner.cleanup_pending
    ]
    if pending:
        raise ConfigEntryNotReady(
            "Old Bluetooth cleanup is unconfirmed for " + ", ".join(pending)
            + "; check the adapter/proxy. Setup will retry after release."
        )

    stored_default = entry.data.get(CONF_DEFAULT_PASSCODE)
    if stored_default in (None, "", "0000"):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_DEFAULT_PASSCODE: DEFAULT_VALVE_PASSCODE,
            },
        )

    device_registry = dr.async_get(hass)
    discovery_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, DISCOVERY_VIA_DEVICE_ID)},
        manufacturer=DEFAULT_MANUFACTURER,
        model=DISCOVERY_DEVICE_MODEL,
        name=DISCOVERY_DEVICE_NAME,
        entry_type=DeviceEntryType.SERVICE,
    )

    discovery_manager = ValveDiscoveryManager(hass, entry.entry_id)
    await discovery_manager.async_setup()

    connection_manager = ValveConnectionManager(hass, entry, discovery_manager)
    await connection_manager.async_setup()

    maintenance = ValveMaintenance(hass, entry, connection_manager)
    maintenance.async_setup()
    extended = ValveExtendedData(hass, entry, connection_manager)
    extended.async_setup()

    entry.runtime_data = ChandlerRuntimeData(
        discovery_device_id=discovery_device.id,
        discovery_manager=discovery_manager,
        connection_manager=connection_manager,
        maintenance=maintenance,
        extended=extended,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def _handle_stop(_: object) -> None:
        await connection_manager.async_shutdown()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _handle_stop)
    )
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    _LOGGER.debug("Chandler Legacy View setup complete for entry %s", entry.entry_id)
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ChandlerConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a valve device only if this entry has not heard it since setup.

    Home Assistant calls this when a user deletes a device. A valve heard
    since setup still has a connection and live entities in this entry, so
    deleting it would leave them without registry entries; a valve that was
    replaced or moved out of range can be removed after a restart. The
    Bluetooth discovery service device always stays.
    """

    runtime = entry.runtime_data
    for domain, identifier in device_entry.identifiers:
        if domain != DOMAIN:
            continue
        if identifier == DISCOVERY_VIA_DEVICE_ID:
            return False
        if (
            runtime.connection_manager.get_connection(identifier) is not None
            or identifier in runtime.discovery_manager.devices
        ):
            return False
    return True


def get_configured_passcode(entry: ConfigEntry, address: str | None = None) -> str | None:
    """Return the valve override, entry default, or factory passcode ``1234``.

    With no address, use the entry default. Blank and ``0000`` values fall
    back to the next applicable default. Strip whitespace without validating
    the resulting PIN or contacting the valve.
    """

    overrides = entry.options.get(CONF_DEVICE_PASSCODES, {})
    if address is not None:
        override_passcode = overrides.get(address)
        if override_passcode is not None:
            normalized_override = str(override_passcode).strip()
            if normalized_override and normalized_override != "0000":
                return normalized_override

    default_passcode = entry.data.get(CONF_DEFAULT_PASSCODE)
    if default_passcode is None:
        return DEFAULT_VALVE_PASSCODE

    normalized_default = str(default_passcode).strip()
    if not normalized_default or normalized_default == "0000":
        return DEFAULT_VALVE_PASSCODE

    return normalized_default


async def async_unload_entry(hass: HomeAssistant, entry: ChandlerConfigEntry) -> bool:
    """Unload platforms and local runtime, retaining any quarantined I/O owner.

    Return False if HA refuses platform unload. True means logical unload
    completed; it does not prove physical Bluetooth release. Replacement
    setup waits for an unconfirmed old owner to settle.
    """

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False

    data = entry.runtime_data
    await data.extended.async_unload()
    await data.maintenance.async_unload()
    try:
        if not await data.connection_manager.async_unload():
            # Logical unload can finish with the external owner in
            # quarantine. FAILED_UNLOAD is terminal in HA; instead
            # replacement setup retries until release is confirmed.
            _LOGGER.error(
                "Entry %s unloaded with Bluetooth cleanup quarantined; "
                "replacement setup will retry until the adapter/proxy "
                "confirms release", entry.entry_id,
            )
    finally:
        await data.discovery_manager.async_unload()

    # Home Assistant removes entry.runtime_data once this returns.
    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ChandlerConfigEntry) -> None:
    """Apply monitoring preferences live, or reload when credentials changed."""

    runtime: ChandlerRuntimeData | None = getattr(entry, "runtime_data", None)
    manager = runtime.connection_manager if runtime else None
    if manager is not None and not manager.authentication_configuration_changed():
        await manager.async_apply_preferences()
    else:
        await hass.config_entries.async_reload(entry.entry_id)
