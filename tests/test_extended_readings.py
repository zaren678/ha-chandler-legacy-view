"""EVB019 Advanced Settings (118) and Status and History (119).

The parsers were ported unchanged from the fork, which derived them from the
Water System app; no response from a real valve has been captured yet. These
tests lock in that behaviour, including the fork's expectation that every
History packet starts with the 119 119 header.
"""

from homeassistant.core import CoreState
from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import DATA_CONNECTION_MANAGER, DATA_EXTENDED, DOMAIN
from custom_components.chandler_legacy_view.extended import ExtendedReading
from packets import MODERN_422
from custom_components.chandler_legacy_view.extended_data import (
    advanced_settings_packet_index,
    history_graphs_complete,
    parse_advanced_settings,
    parse_status_and_history,
)

POSITIONS = bytes((45, 30, 10, 0x80 | 5, 12, 6, 0, 0))


def advanced_packets(positions: bytes = POSITIONS) -> list[bytes]:
    first = bytearray(20)
    first[0:3] = bytes((118, 118, 0))
    first[4:8] = bytes((7, 20, 0x34, 0x12))  # day override, reserve, grains low/high
    first[10] = 3
    first[19] = 66
    second = bytearray(20)
    second[0:3] = bytes((118, 118, 1))
    second[3:11] = positions
    return [bytes(first), bytes(second)]


def stats_packet() -> bytes:
    packet = bytearray(20)
    packet[0:3] = bytes((119, 119, 0))
    packet[3:5] = (150).to_bytes(2, "big")  # 1.50 GPM
    packet[5:8] = (123456).to_bytes(3, "big")
    packet[8:11] = (2345).to_bytes(3, "big")
    packet[11:13] = (321).to_bytes(2, "big")
    packet[13:15] = (12).to_bytes(2, "big")
    packet[15] = 0
    packet[16] = 0b0000_0110  # shutoff and bypass settings
    packet[17] = 8  # prefill soak
    return bytes(packet)


def history_packets() -> list[bytes]:
    day = [bytes((119, 119, 1)) + bytes(range(1, 18)),
           bytes((119, 119)) + bytes(range(18, 36)),
           bytes((119, 119)) + bytes(range(36, 54)),
           bytes((119, 119, 54, 55, 56))[:5] + bytes((56,))]
    regen = [bytes((119, 119, 2, 68)) + bytes(16),
             bytes((119, 119)) + bytes(18), bytes((119, 119)) + bytes(18),
             bytes((119, 119)) + bytes(18), bytes((119, 119)) + bytes(6) + bytes((57,))]
    peak = [bytes((119, 119, 3)) + bytes([25] * 17),
            bytes((119, 119)) + bytes([25] * 18), bytes((119, 119)) + bytes([25] * 18),
            bytes((119, 119, 25, 25, 25, 58))]
    return [stats_packet(), *day, *regen, *peak]


def test_advanced_settings_packets_must_arrive_in_order():
    first, second = advanced_packets()
    assert advanced_settings_packet_index(first, {}) == 0
    assert advanced_settings_packet_index(second, {}) is None
    assert advanced_settings_packet_index(second, {0: first}) == 1
    assert advanced_settings_packet_index(first[:19] + b"\x00", {}) is None


def test_advanced_settings_decode_positions_and_settings():
    data = parse_advanced_settings(advanced_packets(), has_salt_dose=False)
    assert data.positions == (45, 30, 10, 5, 12, 6, 0, 0)
    assert data.position_not_adjustable == (False, False, False, True, False, False, False, False)
    assert (data.regen_day_override, data.reserve_capacity) == (7, 20)
    assert (data.resin_grains_capacity, data.air_recharge_frequency) == (0x1234, 3)
    salt = parse_advanced_settings(advanced_packets(bytes((1, 2, 3, 4, 0x80 | 10, 6, 7, 8))), has_salt_dose=True)
    assert (salt.positions[4], salt.position_not_adjustable[4]) == (138, False)
    assert parse_advanced_settings(advanced_packets()[:1], has_salt_dose=False) is None


def test_status_and_history_decode_counters_and_graphs():
    packets = history_packets()
    assert history_graphs_complete(packets)
    data = parse_status_and_history(packets, firmware_version=440, is_twin=False)
    assert data.current_water_flow == 1.5
    assert (data.total_gallons, data.total_gallons_resettable) == (123456, 2345)
    assert (data.regen_counter, data.regen_counter_resettable) == (321, 12)
    assert (data.shutoff_setting, data.bypass_setting, data.display_off) == (True, True, False)
    assert data.is_prefill_soak_mode is True
    assert len(data.water_usage_day) == 62 and data.water_usage_day[0] == 10.0
    assert len(data.water_usage_regen) == 42
    assert len(data.peak_flow) == 62 and data.peak_flow[0] == 2.5
    assert parse_status_and_history([], firmware_version=440, is_twin=False) is None


async def setup_with_enabled(hass, runtime_factory, entry_factory, bluetooth_io, transport, suffixes):
    entry = entry_factory()
    registry = er.async_get(hass)
    for suffix in suffixes:
        registry.async_get_or_create("sensor", DOMAIN, f"valve-a_{suffix}", config_entry=entry)
    await runtime_factory(entry=entry)
    valve = transport.valve()
    valve.firmware_version = 422
    payload = bytearray(MODERN_422)
    payload[11] = 10  # CenturionNitroSidekick, the aeration family
    bluetooth_io.advertise(name="CS_Aeration_Fltr", payload=bytes(payload))
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN][entry.entry_id]
    return valve, runtime[DATA_CONNECTION_MANAGER].get_connection("valve-a"), runtime[DATA_EXTENDED]


def state(hass, suffix):
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"valve-a_{suffix}")
    return hass.states.get(entity_id) if entity_id else None


async def test_entities_are_disabled_by_default_and_cause_no_reads(
    hass, runtime_factory, bluetooth_io, transport, clock,
):
    await runtime_factory()
    valve = transport.valve()
    valve.firmware_version = 422
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, "valve-a_history_total_gallons")
    assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    hass.set_state(CoreState.running)
    await clock.advance(7 * 3600)
    await clock.drain()
    assert not any(payload in (b"v" * 20, b"w" * 20) for _, payload in valve.writes)


async def test_enabled_entities_read_and_publish(
    hass, runtime_factory, entry_factory, bluetooth_io, transport, clock,
):
    valve, connection, extended = await setup_with_enabled(
        hass, runtime_factory, entry_factory, bluetooth_io, transport,
        ("regen_pos_1", "regen_pos_4", "history_total_gallons", "history_water_usage_day"),
    )
    assert state(hass, "regen_pos_1").state == "unavailable"
    valve.advanced_settings.append(advanced_packets())
    valve.history.append(history_packets())
    hass.set_state(CoreState.running)
    await clock.run(extended.async_read(connection, ExtendedReading.ADVANCED_SETTINGS))
    await clock.run(extended.async_read(connection, ExtendedReading.HISTORY))
    await hass.async_block_till_done()

    decompress = state(hass, "regen_pos_1")
    assert decompress.state == "45"
    assert decompress.attributes["unit_of_measurement"] == "s"
    assert decompress.name.endswith("Decompress duration")
    assert state(hass, "regen_pos_4").attributes["not_adjustable"] is True
    total = state(hass, "history_total_gallons")
    assert total.state == "123456"
    assert total.attributes["device_class"] == "water"
    usage = state(hass, "history_water_usage_day")
    assert len(usage.attributes["water_usage_day"]) == 62


async def test_interest_triggers_an_initial_read_after_startup(
    hass, runtime_factory, entry_factory, bluetooth_io, transport, clock,
):
    valve, _, _ = await setup_with_enabled(
        hass, runtime_factory, entry_factory, bluetooth_io, transport, ("regen_pos_1",),
    )
    valve.advanced_settings.append(advanced_packets())
    hass.set_state(CoreState.running)
    await clock.until(lambda: state(hass, "regen_pos_1").state == "45", budget=200)
    assert not any(payload == b"w" * 20 for _, payload in valve.writes)
