"""EVB019 clock synchronization: Set Time payload, button, and drift checks."""

from datetime import datetime, timedelta

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.chandler_legacy_view.clock import create_set_time_payload
from custom_components.chandler_legacy_view.const import (
    CONF_CLOCK_SYNC_INTERVAL_HOURS, DATA_CONNECTION_MANAGER, DATA_MAINTENANCE, DOMAIN,
)
from custom_components.chandler_legacy_view.maintenance import (
    clock_drift_minutes, normalize_clock_sync_interval_hours,
)
from packets import EVB034_622, dashboard_frames
from test_cycle_status import cycle_dashboard


@pytest.mark.parametrize(("when", "fields"), [
    (datetime(2026, 8, 16, 9, 7, 5), [84, 9, 7, 0, 5]),
    (datetime(2026, 8, 16, 0, 1, 2), [84, 12, 1, 0, 2]),
    (datetime(2026, 8, 16, 12, 34, 56), [84, 12, 34, 1, 56]),
    (datetime(2026, 8, 16, 23, 59, 58), [84, 11, 59, 1, 58]),
])
def test_set_time_payload_matches_the_app_layout(when, fields):
    payload = create_set_time_payload(when)
    assert len(payload) == 20
    assert list(payload[13:18]) == fields
    assert payload[:13] == b"u" * 13 and payload[18:] == b"uu"


def test_clock_drift_and_interval_helpers():
    assert clock_drift_minutes(11, 58, True, datetime(2026, 8, 17, 0, 2)) == 4
    assert clock_drift_minutes(12, 0, False, datetime(2026, 8, 17, 0, 0)) == 0
    assert clock_drift_minutes(12, 0, True, datetime(2026, 8, 17, 12, 0)) == 0
    assert clock_drift_minutes(24, 0, False, datetime(2026, 8, 17, 12, 0)) is None
    assert normalize_clock_sync_interval_hours(None) == 6
    assert normalize_clock_sync_interval_hours(0) == 1
    assert normalize_clock_sync_interval_hours(200) == 168


def valve_clock(offset_minutes: float) -> dict:
    """Dashboard clock fields for local time shifted by the given minutes."""
    shifted = dt_util.now() + timedelta(minutes=offset_minutes)
    return {"hour": shifted.hour % 12 or 12, "minute": shifted.minute, "is_pm": shifted.hour >= 12}


def entity_id(hass, platform, suffix):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"valve-a_{suffix}")


async def setup_valve(hass, runtime_factory, bluetooth_io, transport):
    entry = await runtime_factory()
    valve = transport.valve()
    valve.firmware_version = 422
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN][entry.entry_id]
    return entry, valve, runtime[DATA_CONNECTION_MANAGER].get_connection("valve-a"), runtime[DATA_MAINTENANCE]


async def test_sync_time_button_writes_local_time(hass, runtime_factory, bluetooth_io, transport, clock):
    _, valve, _, _ = await setup_valve(hass, runtime_factory, bluetooth_io, transport)
    button = entity_id(hass, "button", "sync_time")
    last_sync = entity_id(hass, "sensor", "last_clock_sync")
    assert hass.states.get(button).name.endswith("Sync time")
    assert hass.states.get(last_sync).state == "unknown"

    requests = valve.dashboard_requests
    await clock.run(hass.services.async_call("button", "press", {"entity_id": button}, blocking=True))
    await hass.async_block_till_done()

    assert len(valve.clock_writes) == 1
    hour, minute, is_pm, _second = valve.clock_writes[0]
    now = dt_util.now()
    assert (hour, bool(is_pm)) == (now.hour % 12 or 12, now.hour >= 12)
    assert abs(minute - now.minute) in (0, 1, 59)
    # Authenticated read before the write, then a readback of the new clock.
    assert valve.dashboard_requests == requests + 2
    assert hass.states.get(last_sync).state not in ("unknown", "unavailable")


@pytest.mark.parametrize(("offset", "writes"), [(10, 1), (-12, 1), (3, 0)])
async def test_clock_check_syncs_only_past_the_drift_limit(
    hass, runtime_factory, bluetooth_io, transport, clock, offset, writes,
):
    _, valve, connection, maintenance = await setup_valve(hass, runtime_factory, bluetooth_io, transport)
    valve.dashboards.append(dashboard_frames(**valve_clock(offset)))
    await clock.run(maintenance.async_check_clock(connection))
    assert len(valve.clock_writes) == writes
    assert (maintenance.state(connection).last_clock_sync is not None) == bool(writes)


async def test_clock_check_waits_for_an_idle_valve(hass, runtime_factory, bluetooth_io, transport, clock):
    _, valve, connection, maintenance = await setup_valve(hass, runtime_factory, bluetooth_io, transport)
    active = cycle_dashboard(1, active=1, timer=4)
    first = bytearray(active[0])
    first[3:6] = bytes((1, 0, 0))  # Far from local time.
    active[0] = bytes(first)
    valve.dashboards.append(active)
    await clock.run(maintenance.async_check_clock(connection))
    assert valve.clock_writes == []


async def test_disabled_polling_starts_no_clock_checks(hass, runtime_factory, bluetooth_io, transport, clock):
    entry, valve, connection, maintenance = await setup_valve(hass, runtime_factory, bluetooth_io, transport)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    await hass.async_block_till_done()
    attempts = len(transport.attempts)
    maintenance._handle_clock_interval(None)
    await clock.drain()
    assert len(transport.attempts) == attempts


async def test_options_reschedule_the_clock_check(hass, runtime_factory, bluetooth_io, transport, clock):
    entry, _, _, maintenance = await setup_valve(hass, runtime_factory, bluetooth_io, transport)
    assert maintenance.clock_sync_interval == timedelta(hours=6)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CLOCK_SYNC_INTERVAL_HOURS: 12},
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_CLOCK_SYNC_INTERVAL_HOURS] == 12
    assert maintenance.clock_sync_interval == timedelta(hours=12)
    assert maintenance._clock_interval == timedelta(hours=12)


async def test_evb034_offers_no_clock_entities(hass, runtime_factory, bluetooth_io):
    await runtime_factory()
    bluetooth_io.advertise(payload=EVB034_622)
    await hass.async_block_till_done()
    assert entity_id(hass, "button", "sync_time") is None
    assert entity_id(hass, "sensor", "last_clock_sync") is None
