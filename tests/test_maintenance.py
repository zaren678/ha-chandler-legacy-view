"""Dashboard watchdog: retry, then ask for external recovery, then clear."""

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import (
    CONF_WATCHDOG_TIMEOUT_MINUTES, DATA_CONNECTION_MANAGER, DATA_MAINTENANCE, DOMAIN,
)
from custom_components.chandler_legacy_view.maintenance import (
    dashboard_is_stale,
    normalize_watchdog_timeout_minutes,
    run_refresh_attempts,
    watchdog_timeout_duration,
)
from packets import dashboard_frames
from test_cycle_status import cycle_dashboard


def test_dashboard_staleness_uses_the_last_success_or_startup_grace():
    now = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)
    limit = timedelta(minutes=35)
    assert not dashboard_is_stale(now - timedelta(minutes=35), now - timedelta(hours=1), now, limit)
    assert dashboard_is_stale(now - timedelta(minutes=35, seconds=1), now - timedelta(hours=1), now, limit)
    assert not dashboard_is_stale(None, now - timedelta(minutes=30), now, limit)
    assert dashboard_is_stale(None, now - timedelta(minutes=36), now, limit)


def test_watchdog_timeout_is_normalized():
    assert normalize_watchdog_timeout_minutes(None) == 35
    assert normalize_watchdog_timeout_minutes(5) == 20
    assert normalize_watchdog_timeout_minutes(2000) == 1440
    assert normalize_watchdog_timeout_minutes("bad") == 35
    assert watchdog_timeout_duration("45") == timedelta(minutes=45)


async def test_refresh_attempts_stop_at_the_first_success():
    calls, sleeps = [], []

    async def refresh(attempt):
        calls.append(attempt)
        return attempt == 2

    async def sleep(delay):
        sleeps.append(delay)

    assert await run_refresh_attempts(refresh, sleep=sleep) == 2
    assert (calls, sleeps) == ([1, 2], [30])
    calls.clear()
    assert await run_refresh_attempts(lambda attempt: _false(calls, attempt), sleep=sleep) is None
    assert calls == [1, 2, 3]


async def _false(calls, attempt):
    calls.append(attempt)
    return False


async def setup_valve(hass, runtime_factory, bluetooth_io, transport, clock):
    entry = await runtime_factory()
    valve = transport.valve()
    valve.firmware_version = 422
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN][entry.entry_id]
    connection = runtime[DATA_CONNECTION_MANAGER].get_connection("valve-a")
    return entry, valve, connection, runtime[DATA_MAINTENANCE]


def entity_id(hass, platform, suffix):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"valve-a_{suffix}")


async def test_failed_refreshes_require_recovery_until_a_reading_arrives(
    hass, runtime_factory, bluetooth_io, transport, clock,
):
    entry, valve, connection, maintenance = await setup_valve(
        hass, runtime_factory, bluetooth_io, transport, clock,
    )
    valve.dashboards.append(dashboard_frames(gallons=100))
    await clock.run(connection.async_refresh())
    recovery = entity_id(hass, "binary_sensor", "recovery_required")
    last_update = entity_id(hass, "sensor", "last_successful_update")
    assert hass.states.get(recovery).state == "off"
    first_success = connection.last_success
    assert hass.states.get(last_update).state == first_success.replace(microsecond=0).isoformat()

    bluetooth_io.expire()
    await hass.async_block_till_done()
    await clock.advance(36 * 60)
    await clock.run(maintenance.async_check_recovery(connection))
    await hass.async_block_till_done()
    state = hass.states.get(recovery)
    assert state.state == "on"
    assert state.attributes["watchdog_timeout_minutes"] == 35
    assert state.attributes["recovery_refresh_attempts"] == 3
    # Both diagnostics stay available while the valve cannot be reached.
    assert hass.states.get(last_update).state == first_success.replace(microsecond=0).isoformat()

    bluetooth_io.advertise()
    await hass.async_block_till_done()
    valve.dashboards.append(dashboard_frames(gallons=101))
    await clock.run(connection.async_refresh())
    await hass.async_block_till_done()
    assert hass.states.get(recovery).state == "off"
    assert connection.last_success > first_success


async def test_a_successful_retry_avoids_recovery(hass, runtime_factory, bluetooth_io, transport, clock):
    _, valve, connection, maintenance = await setup_valve(
        hass, runtime_factory, bluetooth_io, transport, clock,
    )
    await clock.advance(36 * 60)
    valve.dashboards.append(dashboard_frames(gallons=200))
    requests = valve.dashboard_requests
    await clock.run(maintenance.async_check_recovery(connection))
    await hass.async_block_till_done()
    assert valve.dashboard_requests == requests + 1
    assert hass.states.get(entity_id(hass, "binary_sensor", "recovery_required")).state == "off"


async def test_recovery_is_deferred_during_an_active_cycle(
    hass, runtime_factory, bluetooth_io, transport, clock,
):
    _, valve, connection, maintenance = await setup_valve(
        hass, runtime_factory, bluetooth_io, transport, clock,
    )
    valve.dashboards.append(cycle_dashboard(1, active=1, timer=4))
    await clock.run(connection.async_refresh())
    await clock.advance(36 * 60)
    requests = valve.dashboard_requests
    await clock.run(maintenance.async_check_recovery(connection))
    assert valve.dashboard_requests == requests
    assert hass.states.get(entity_id(hass, "binary_sensor", "recovery_required")).state == "off"


async def test_options_set_the_watchdog_timeout(hass, runtime_factory, bluetooth_io, transport, clock):
    entry, _, _, maintenance = await setup_valve(
        hass, runtime_factory, bluetooth_io, transport, clock,
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_WATCHDOG_TIMEOUT_MINUTES: 90},
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.options[CONF_WATCHDOG_TIMEOUT_MINUTES] == 90
    assert maintenance.watchdog_timeout == timedelta(minutes=90)


async def test_watchdog_waits_for_at_least_one_polling_period(
    hass, runtime_factory, bluetooth_io, transport, clock,
):
    entry, _, connection, maintenance = await setup_valve(
        hass, runtime_factory, bluetooth_io, transport, clock,
    )
    # Default 15-minute polling: the 35-minute timeout governs.
    assert maintenance.stale_after(connection) == timedelta(minutes=35)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"on_demand_poll_interval": 60},
    )
    await hass.async_block_till_done()
    assert maintenance.stale_after(connection) > timedelta(minutes=60)


async def test_disabled_polling_starts_no_watchdog_traffic(
    hass, runtime_factory, bluetooth_io, transport, clock,
):
    entry, valve, connection, maintenance = await setup_valve(
        hass, runtime_factory, bluetooth_io, transport, clock,
    )
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    await hass.async_block_till_done()
    await clock.advance(40 * 60)
    attempts = len(transport.attempts)
    maintenance._handle_watchdog_interval(None)
    await clock.drain()
    assert len(transport.attempts) == attempts
    assert hass.states.get(entity_id(hass, "binary_sensor", "recovery_required")).state == "off"
