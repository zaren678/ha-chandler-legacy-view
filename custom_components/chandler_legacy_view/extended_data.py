"""Parse EVB019 Advanced Settings (118) and Status and History (119) responses.

Ported unchanged in behaviour from the fork (b848078, 455d5d6, 8ff1fb9), where
the decoding follows the Water System app's CsAdvancedSettingsPacket and
CsStatusAndHistoryPacket. These parsers have not been checked against a
captured response from a real valve; tests lock in the fork's behaviour.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

ADVANCED_SETTINGS_OPCODE = 118
STATUS_AND_HISTORY_OPCODE = 119
ADVANCED_SETTINGS_PACKET_COUNT = 2
HISTORY_MAX_PACKETS = 14

_DAY_TAIL, _REGEN_TAIL, _PEAK_TAIL = 56, 57, 58


@dataclass(slots=True, frozen=True)
class ValveAdvancedSettingsData:
    """Regeneration position durations and general settings (118)."""

    positions: tuple[int, ...]
    position_not_adjustable: tuple[bool, ...]
    regen_day_override: int | None = None
    reserve_capacity: int | None = None
    resin_grains_capacity: int | None = None
    air_recharge_frequency: int | None = None


@dataclass(slots=True, frozen=True)
class ValveHistoryData:
    """Counters and usage graphs from Status and History (119)."""

    current_water_flow: float | None = None
    total_gallons: int | None = None
    total_gallons_resettable: int | None = None
    regen_counter: int | None = None
    regen_counter_resettable: int | None = None
    regen_active: int | None = None
    is_prefill_soak_mode: bool | None = None
    shutoff_setting: bool | None = None
    bypass_setting: bool | None = None
    shutoff_state: bool | None = None
    bypass_state: bool | None = None
    display_off: bool | None = None
    water_usage_day: tuple[float, ...] | None = None  # 62 days, gallons
    water_usage_regen: tuple[float, ...] | None = None  # 42 regenerations, gallons
    peak_flow: tuple[float, ...] | None = None  # 62 days, GPM


def advanced_settings_packet_index(packet: bytes, existing: Mapping[int, bytes]) -> int | None:
    """Return 0 or 1 for an Advanced Settings packet in order, else None."""
    if len(packet) != 20:
        return None
    if packet[0] != ADVANCED_SETTINGS_OPCODE or packet[1] != ADVANCED_SETTINGS_OPCODE:
        return None
    index = packet[2]
    if index not in (0, 1) or index in existing:
        return None
    # The first packet ends with 66 ('B'); the second only follows the first.
    if index == 0 and packet[19] != 66:
        return None
    if index == 1 and 0 not in existing:
        return None
    return index


def parse_advanced_settings(
    packets: list[bytes], *, has_salt_dose: bool
) -> ValveAdvancedSettingsData | None:
    """Decode the two-packet response; None if it is incomplete or malformed.

    Positions are bytes 3-10 of the second packet. The high bit marks a
    position the app does not let users adjust, and the app decodes such a
    signed byte as value + 128. A metered softener's position 5 is the salt
    dose in pounds, which uses the full byte.
    """
    if len(packets) != ADVANCED_SETTINGS_PACKET_COUNT:
        return None
    first, second = packets
    if len(first) != 20 or len(second) != 20:
        return None
    positions: list[int] = []
    not_adjustable: list[bool] = []
    for index in range(8):
        raw = second[3 + index]
        if has_salt_dose and index == 4:
            positions.append(raw)
            not_adjustable.append(False)
        elif raw & 0x80:
            positions.append(raw - 128)
            not_adjustable.append(True)
        else:
            positions.append(raw)
            not_adjustable.append(False)
    return ValveAdvancedSettingsData(
        positions=tuple(positions),
        position_not_adjustable=tuple(not_adjustable),
        regen_day_override=first[4],
        reserve_capacity=first[5],
        resin_grains_capacity=(first[7] << 8) | first[6],
        air_recharge_frequency=first[10],
    )


def is_history_packet(packet: bytes) -> bool:
    """Return whether a notification belongs to a Status and History response."""
    return len(packet) >= 3 and packet[0] == STATUS_AND_HISTORY_OPCODE and packet[1] == STATUS_AND_HISTORY_OPCODE


def history_graphs_complete(packets: list[bytes]) -> bool:
    """Return whether the day, regeneration, and peak graphs have all ended."""
    if len(packets) < 4:
        return False
    tails = {packet[-1] for packet in packets if len(packet) in (6, 9)}
    return {_DAY_TAIL, _REGEN_TAIL, _PEAK_TAIL} <= tails


def _high_low(low: int, high: int) -> int:
    return (high << 8) | low


def _high_med_low(low: int, med: int, high: int) -> int:
    return (high << 16) | (med << 8) | low


def _bit(value: int, bit: int) -> bool:
    return bool((value >> bit) & 1)


def parse_status_and_history(
    packets: list[bytes], *, firmware_version: int | None, is_twin: bool
) -> ValveHistoryData | None:
    """Decode counters and graphs; None when nothing usable was received.

    Follows the app's packet state machine: packet 0 holds counters and flags,
    packets 1-3 start the day, regeneration, and peak-flow graphs, and
    continuation packets fill them until each graph's end marker (56/57/58).
    """
    history = [packet for packet in packets if is_history_packet(packet)]
    if not history:
        return None
    stats = next(
        (packet for packet in history if packet[2] == 0 and len(packet) in (17, 19, 20)), None
    )
    if stats is None:
        stats = history[0]
        if len(stats) < 17:
            return None
    firmware = firmware_version if firmware_version is not None else 500

    current_flow = total = total_reset = regen = regen_reset = regen_active = None
    is_prefill = shutoff_setting = bypass_setting = shutoff_state = bypass_state = None
    display_off = None
    if len(stats) >= 19 or (len(stats) >= 17 and firmware <= 210 and not is_twin):
        current_flow = _high_low(stats[4], stats[3]) / 100.0
        total = _high_med_low(stats[7], stats[6], stats[5])
        total_reset = _high_med_low(stats[10], stats[9], stats[8])
        regen = _high_low(stats[12], stats[11])
        regen_reset = _high_low(stats[14], stats[13])
        regen_active = stats[15]
        if firmware >= 410 or is_twin:
            flags = stats[16]
            shutoff_setting = _bit(flags, 1)
            bypass_setting = _bit(flags, 2)
            shutoff_state = _bit(flags, 3)
            bypass_state = _bit(flags, 4)
            display_off = _bit(flags, 5)
        if (firmware >= 210 or is_twin) and len(stats) > 17:
            is_prefill = (stats[17] & 8) != 0

    water_day = [0.0] * 62
    water_regen = [0.0] * 42
    peak_flow = [0.0] * 62
    day = regen_packets = peak = 0
    day_done = regen_done = peak_done = False

    def set_day(packet: bytes, start: int, end: int, offset: int) -> None:
        nonlocal day
        day += 1
        if not day_done:
            for index in range(start, end):
                if 0 <= index + offset < 62:
                    water_day[index + offset] = packet[index] * 10.0

    def set_regen(packet: bytes, start: int, end: int, offset: int, initial: bool) -> None:
        nonlocal regen_packets
        regen_packets += 1
        if regen_done:
            return
        for index in range(start, end, 2):
            slot = (index + offset) // 2 if initial else index // 2 + offset
            if 0 <= slot < 42 and index + 1 < len(packet):
                water_regen[slot] = float(packet[index] * 256 + packet[index + 1])

    def set_peak(packet: bytes, start: int, end: int, offset: int) -> None:
        nonlocal peak
        peak += 1
        if not peak_done:
            for index in range(start, end):
                if 0 <= index + offset < 62:
                    peak_flow[index + offset] = packet[index] * 10.0 / 100.0

    for packet in history:
        kind = packet[2]
        if (day == 0 or day > 3) and (regen_packets == 0 or regen_packets > 4) and (peak == 0 or peak > 3):
            if kind == 0:
                continue
            if kind == 1 and len(packet) == 20:
                set_day(packet, 3, 20, -3)
                continue
            if kind == 2 and len(packet) == 20 and packet[3] == 68:
                set_regen(packet, 4, 20, -4, True)
                continue
            if kind == 3 and len(packet) == 20:
                set_peak(packet, 3, 20, -3)
                continue
        if day > 0 and not day_done:
            if day == 1 and len(packet) == 20:
                set_day(packet, 0, 20, 17)
                continue
            if day == 2 and len(packet) == 20:
                set_day(packet, 0, 20, 37)
                continue
            if day == 3 and len(packet) == 6:
                set_day(packet, 0, 5, 57)
                day_done = packet[5] == _DAY_TAIL
                continue
        if regen_packets > 0 and not regen_done:
            if regen_packets in (1, 2, 3) and len(packet) == 20:
                set_regen(packet, 0, 20, (8, 18, 28)[regen_packets - 1], False)
                continue
            if regen_packets == 4 and len(packet) == 9:
                set_regen(packet, 0, 8, 38, False)
                regen_done = packet[8] == _REGEN_TAIL
                continue
        if peak > 0 and not peak_done:
            if peak == 1 and len(packet) == 20:
                set_peak(packet, 0, 20, 17)
                continue
            if peak == 2 and len(packet) == 20:
                set_peak(packet, 0, 20, 37)
                continue
            if peak == 3 and len(packet) == 6:
                set_peak(packet, 0, 5, 57)
                if packet[5] == _PEAK_TAIL:
                    peak_done = True
                    day = regen_packets = peak = 0
                continue

    has_graph_data = any(water_day) or any(water_regen) or any(peak_flow)
    if total is None and not has_graph_data:
        return None
    return ValveHistoryData(
        current_water_flow=current_flow,
        total_gallons=total,
        total_gallons_resettable=total_reset,
        regen_counter=regen,
        regen_counter_resettable=regen_reset,
        regen_active=regen_active,
        is_prefill_soak_mode=is_prefill,
        shutoff_setting=shutoff_setting,
        bypass_setting=bypass_setting,
        shutoff_state=shutoff_state,
        bypass_state=bypass_state,
        display_off=display_off,
        water_usage_day=tuple(water_day),
        water_usage_regen=tuple(water_regen),
        peak_flow=tuple(peak_flow),
    )
