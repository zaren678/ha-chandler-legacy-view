"""Regression: an EVB019 CS_Aeration_Fltr (type 10, C4.40) seen only via short broadcasts.

This mirrors a real installation captured on 2026-08-05: the valve advertises
only the 8-byte status/counter layout, so firmware and program come from the
authenticated DeviceList. Packets are rebuilt from synthetic helpers; the
device's serial number and address are not used.
"""

from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import DATA_CONNECTION_MANAGER, DOMAIN
from custom_components.chandler_legacy_view.cycle import cycle_program
from packets import device_list_frame
from test_cycle_actions import press
from test_cycle_status import cycle_dashboard, cycle_state

# Short broadcast layout: status (login required), error 0, 9:12, counter 230.
SHORT_BROADCAST = bytes.fromhex("0100090ce663")
VALVE_TYPE = 10  # CenturionNitroSidekick
FIRMWARE = 440


def device_list(*, status: int, counter: int) -> bytes:
    """An 18-byte C4.40 DeviceList reporting valve type 10, not a twin."""
    packet = bytearray(device_list_frame(status=status, counter=counter, firmware=FIRMWARE))
    packet[3] = VALVE_TYPE
    return bytes(packet[:18])


def registered(hass, platform, suffix):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"valve-a_{suffix}")


async def test_aeration_filter_identified_by_device_list_gets_every_feature(
    hass, runtime_factory, bluetooth_io, transport, clock,
):
    entry = await runtime_factory()
    valve = transport.valve()
    valve.firmware_version = FIRMWARE
    valve.connection_counter = 231
    valve.device_lists.append([device_list(status=0, counter=231)])
    valve.auth_replies.append([device_list(status=128, counter=232)])
    bluetooth_io.advertise(name="CS_Aeration_Fltr", manufacturer_data={1850: SHORT_BROADCAST})
    await hass.async_block_till_done()
    connection = hass.data[DOMAIN][entry.entry_id][DATA_CONNECTION_MANAGER].get_connection("valve-a")

    # Short broadcasts publish no firmware; the first authenticated poll does.
    valve.dashboards.append(cycle_dashboard(0, active=0, timer=0))
    await clock.run(connection.async_poll())
    await hass.async_block_till_done()
    capabilities = connection.entity_capabilities
    assert (capabilities.firmware_version, capabilities.valve_type_full) == (FIRMWARE, VALVE_TYPE)
    assert capabilities.valve_type == "CenturionNitroSidekick"
    assert cycle_program(capabilities) == (
        "service", "decompress", "air_release", "backwash", "rest", "air_draw", "rapid_rinse",
    )

    expected = {
        "sensor": ("current_cycle", "cycle_time_remaining", "regeneration_time",
                   "last_successful_update", "last_clock_sync", "present_flow"),
        "binary_sensor": ("regeneration_active", "valve_moving", "valve_error", "recovery_required"),
        "button": ("regenerate_now", "advance_cycle", "regenerate_at_next_scheduled_time",
                   "refresh_now", "sync_time"),
    }
    missing = [f"{platform}.{suffix}" for platform, suffixes in expected.items()
               for suffix in suffixes if registered(hass, platform, suffix) is None]
    assert missing == []
    assert cycle_state(hass, "sensor", "current_cycle").state == "service"
    assert hass.states.get(registered(hass, "button", "regenerate_now")).name.endswith("Backwash now")

    # Backwash now: EVB019 "RN", confirmed by the move to Decompress (1).
    valve.dashboards.append(cycle_dashboard(0, active=0, timer=0))
    valve.cycle_replies.append(cycle_dashboard(1, active=1, timer=4))
    await clock.run(press(hass, "regenerate_now"))
    assert valve.cycle_writes == [b"RN"]
    assert cycle_state(hass, "sensor", "current_cycle").state == "decompress"

    # Advance: Decompress (1) to Air Release (2).
    valve.dashboards.append(cycle_dashboard(1, active=1, timer=4))
    valve.cycle_replies.append(cycle_dashboard(2, active=1, timer=4))
    await clock.run(press(hass, "advance_cycle"))
    assert cycle_state(hass, "sensor", "current_cycle").state == "air_release"
    assert valve.cycle_writes == [b"RN", b"RN"]

    # Back to service; then the clock can be set on this valve.
    valve.dashboards.append(cycle_dashboard(0, active=0, timer=0))
    await clock.run(connection.async_refresh())
    await clock.run(hass.services.async_call(
        "button", "press", {"entity_id": registered(hass, "button", "sync_time")}, blocking=True,
    ))
    assert len(valve.clock_writes) == 1
