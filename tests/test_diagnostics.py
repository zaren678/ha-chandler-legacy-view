"""Diagnostics downloads and deleting stale valve devices."""

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.json import json_dumps

from custom_components.chandler_legacy_view import async_remove_config_entry_device
from custom_components.chandler_legacy_view.const import DOMAIN
from custom_components.chandler_legacy_view.diagnostics import (
    async_get_config_entry_diagnostics,
)
from packets import dashboard_frames, device_list_frame

ADDRESS = "AA:BB:CC:DD:EE:01"


async def test_diagnostics_describe_valves_without_secrets_or_identities(
    hass, runtime_factory, entry_factory, bluetooth_io, transport, clock,
):
    entry = entry_factory(data={"default_passcode": "2468"}, options={
        "device_passcodes": {ADDRESS: "1357"},
        "valve_preferences": {ADDRESS: {"persistent_poll_interval": 5}},
    })
    await runtime_factory(entry=entry)
    valve = transport.valve(ADDRESS)
    valve.firmware_version = 422
    valve.device_lists.append([device_list_frame(status=128, serial=bytes.fromhex("13572468"))])
    valve.dashboards.append(dashboard_frames(gallons=321))
    bluetooth_io.advertise(ADDRESS)
    await hass.async_block_till_done()
    connection = entry.runtime_data.connection_manager.get_connection(ADDRESS)
    await clock.run(connection.async_refresh())
    assert connection.serial_number == "13572468"
    writes = len(valve.writes)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    text = json_dumps(diagnostics)

    # A user may attach this file to a public issue: no passcode, Bluetooth
    # address, or serial number of their equipment may appear in it.
    for secret in ("2468", "1357", ADDRESS, "13572468"):
        assert secret not in text, secret
    assert diagnostics["entry"]["data"]["default_passcode"] == "**REDACTED**"
    assert diagnostics["entry"]["options"]["valve_preferences"] == {
        "valve_1": {"persistent_poll_interval": 5},
    }
    summary = diagnostics["valves"]["valve_1"]
    assert summary["advertisement"]["name"] == "CS_Meter_Soft"
    assert summary["connection"]["available"] is True
    assert summary["connection"]["serial_number_known"] is True
    assert summary["connection"]["dashboard"]["water_usage"] == 321
    # Collecting diagnostics must not talk to the valve.
    assert len(valve.writes) == writes


async def test_only_valves_not_heard_since_setup_can_be_deleted(hass, runtime_factory, bluetooth_io):
    entry = await runtime_factory()
    registry = dr.async_get(hass)
    stale = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "valve-old")},
    )
    bluetooth_io.advertise("valve-a")
    await hass.async_block_till_done()
    devices = {
        identifier: device
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
        for domain, identifier in device.identifiers if domain == DOMAIN
    }

    # A replaced valve that has not been heard since setup can be cleaned up.
    assert await async_remove_config_entry_device(hass, entry, stale)
    # A live valve would be left with entities but no device; the discovery
    # service device anchors every valve.
    assert not await async_remove_config_entry_device(hass, entry, devices["valve-a"])
    assert not await async_remove_config_entry_device(hass, entry, devices["bluetooth"])

    # Losing the signal does not make a valve heard this session deletable.
    bluetooth_io.expire("valve-a")
    await hass.async_block_till_done()
    assert not await async_remove_config_entry_device(hass, entry, devices["valve-a"])
