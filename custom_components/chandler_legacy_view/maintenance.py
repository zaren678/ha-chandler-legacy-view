"""Dashboard watchdog recovery and clock maintenance for Chandler valves.

When no validated Dashboard reading arrives for the configured timeout, the
watchdog tries a few ordinary refreshes. If they all fail, it turns on the
valve's Recovery Required sensor so an automation can restart a Bluetooth
proxy or power-cycle the valve. The next validated reading clears it.

On a configurable interval, EVB019 valves are also refreshed and their clock
is set to Home Assistant's local time when it has drifted by more than five
minutes, so regeneration starts at the expected time.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .connection import ValveConnection, ValveConnectionManager
from .connection_entity import is_confirmed_evb019
from .const import CONF_CLOCK_SYNC_INTERVAL_HOURS, CONF_WATCHDOG_TIMEOUT_MINUTES
from .freshness import RECOVERY_ALLOWANCE
from .models import ValveDashboardData

_LOGGER = logging.getLogger(__name__)

WATCHDOG_CHECK_INTERVAL = timedelta(minutes=5)
DEFAULT_WATCHDOG_TIMEOUT_MINUTES = 35
MIN_WATCHDOG_TIMEOUT_MINUTES = 20
MAX_WATCHDOG_TIMEOUT_MINUTES = 1440
RECOVERY_REFRESH_ATTEMPTS = 3
RECOVERY_REFRESH_RETRY_DELAY_SECONDS = 30

DEFAULT_CLOCK_SYNC_INTERVAL_HOURS = 6
MIN_CLOCK_SYNC_INTERVAL_HOURS = 1
MAX_CLOCK_SYNC_INTERVAL_HOURS = 168
CLOCK_DRIFT_LIMIT_MINUTES = 5


def normalize_watchdog_timeout_minutes(value: object) -> int:
    """Return a supported watchdog timeout in whole minutes."""
    try:
        timeout = int(value)
    except (TypeError, ValueError, OverflowError):
        timeout = DEFAULT_WATCHDOG_TIMEOUT_MINUTES
    return max(MIN_WATCHDOG_TIMEOUT_MINUTES, min(timeout, MAX_WATCHDOG_TIMEOUT_MINUTES))


def watchdog_timeout_duration(value: object) -> timedelta:
    """Return the normalized watchdog timeout as a duration."""
    return timedelta(minutes=normalize_watchdog_timeout_minutes(value))


def normalize_clock_sync_interval_hours(value: object) -> int:
    """Return a supported clock-maintenance interval in whole hours."""
    try:
        interval = int(value)
    except (TypeError, ValueError, OverflowError):
        interval = DEFAULT_CLOCK_SYNC_INTERVAL_HOURS
    return max(MIN_CLOCK_SYNC_INTERVAL_HOURS, min(interval, MAX_CLOCK_SYNC_INTERVAL_HOURS))


def clock_sync_interval_duration(value: object) -> timedelta:
    """Return the normalized clock-maintenance interval as a duration."""
    return timedelta(hours=normalize_clock_sync_interval_hours(value))


def valve_clock_minutes(hour: int, minute: int, is_pm: bool) -> int | None:
    """Convert a valve clock reading to minutes after midnight."""
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        return None
    if hour > 12:
        return hour * 60 + minute
    return ((hour % 12) + (12 if is_pm else 0)) * 60 + minute


def clock_drift_minutes(hour: int, minute: int, is_pm: bool, local_now: datetime) -> int | None:
    """Return the shortest absolute difference to local time, across midnight."""
    valve_minutes = valve_clock_minutes(hour, minute, is_pm)
    if valve_minutes is None:
        return None
    local_minutes = local_now.hour * 60 + local_now.minute
    return abs(((valve_minutes - local_minutes + 720) % 1440) - 720)


def dashboard_is_stale(
    last_success: datetime | None,
    monitoring_started: datetime,
    now: datetime,
    stale_after: timedelta,
) -> bool:
    """Return whether Dashboard data has exceeded the watchdog grace period."""
    reference = last_success or monitoring_started
    return now - reference > stale_after


def cycle_is_active(dashboard: ValveDashboardData | None) -> bool:
    """Return whether the last Dashboard reported a regeneration or brine soak."""
    if dashboard is None:
        return False
    cycle = dashboard.cycle
    if cycle is not None and (cycle.active is not None or cycle.soaking is not None):
        return cycle.active is True or cycle.soaking is True
    return bool(dashboard.regen_active) or bool(dashboard.prefill_soak_mode)


async def run_refresh_attempts(
    refresh: Callable[[int], Awaitable[bool]],
    *,
    attempts: int = RECOVERY_REFRESH_ATTEMPTS,
    retry_delay: float = RECOVERY_REFRESH_RETRY_DELAY_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int | None:
    """Run bounded refresh attempts and return the successful attempt number."""
    for attempt in range(1, attempts + 1):
        if await refresh(attempt):
            return attempt
        if attempt < attempts:
            await sleep(retry_delay)
    return None


@dataclass
class ValveMaintenanceState:
    """Maintenance status for one valve; listeners take no arguments."""

    monitoring_started: datetime
    recovery_required: bool = False
    recovery_since: datetime | None = None
    last_clock_sync: datetime | None = None
    listeners: list[Callable[[], None]] = field(default_factory=list)


class ValveMaintenance:
    """Run the Dashboard watchdog for every valve of one config entry.

    Use on the HA event loop. Checks run as config entry background tasks,
    so unloading the entry cancels any refresh attempts still in progress.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, connections: ValveConnectionManager
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._connections = connections
        self._states: dict[str, ValveMaintenanceState] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._clock_tasks: dict[str, asyncio.Task[None]] = {}
        self._clock_interval: timedelta | None = None
        self._cancel_clock_interval: CALLBACK_TYPE | None = None
        self._unsubscribers: list[CALLBACK_TYPE] = []
        self._unloaded = False

    @callback
    def async_setup(self) -> None:
        """Start the periodic watchdog and clock maintenance."""
        self._unsubscribers.append(
            async_track_time_interval(
                self._hass, self._handle_watchdog_interval, WATCHDOG_CHECK_INTERVAL
            )
        )
        self._reschedule_clock_interval()
        self._unsubscribers.append(self._entry.add_update_listener(self._async_options_updated))

    @property
    def clock_sync_interval(self) -> timedelta:
        """Return the configured interval between clock checks."""
        return clock_sync_interval_duration(self._entry.options.get(CONF_CLOCK_SYNC_INTERVAL_HOURS))

    @callback
    def _reschedule_clock_interval(self) -> None:
        interval = self.clock_sync_interval
        if self._cancel_clock_interval is not None:
            if interval == self._clock_interval:
                return
            self._cancel_clock_interval()
        self._clock_interval = interval
        self._cancel_clock_interval = async_track_time_interval(
            self._hass, self._handle_clock_interval, interval
        )

    async def _async_options_updated(self, _hass: HomeAssistant, _entry: ConfigEntry) -> None:
        """Apply a new clock interval without reloading the entry."""
        if not self._unloaded:
            self._reschedule_clock_interval()

    async def async_unload(self) -> None:
        """Stop checks and drop listeners."""
        self._unloaded = True
        while self._unsubscribers:
            self._unsubscribers.pop()()
        if self._cancel_clock_interval is not None:
            self._cancel_clock_interval()
            self._cancel_clock_interval = None
        tasks = [
            task for task in (*self._tasks.values(), *self._clock_tasks.values())
            if not task.done()
        ]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        self._clock_tasks.clear()

    @property
    def watchdog_timeout(self) -> timedelta:
        """Return the configured time without Dashboard data before recovery."""
        return watchdog_timeout_duration(self._entry.options.get(CONF_WATCHDOG_TIMEOUT_MINUTES))

    def stale_after(self, connection: ValveConnection) -> timedelta:
        """Return the configured timeout, but never less than one polling period.

        Upstream allows on-demand intervals up to a day. Without this floor the
        watchdog would refresh a valve during its normal quiet period.
        """
        polling = timedelta(seconds=connection.on_demand_poll_interval + RECOVERY_ALLOWANCE)
        return max(self.watchdog_timeout, polling)

    @callback
    def existing_state(self, address: str) -> ValveMaintenanceState | None:
        """Return the valve's state without starting monitoring, or None if unmonitored."""
        return self._states.get(address)

    @callback
    def state(self, connection: ValveConnection) -> ValveMaintenanceState:
        """Return the valve's state, starting its grace period on first use."""
        address = connection.address
        state = self._states.get(address)
        if state is None:
            state = self._states[address] = ValveMaintenanceState(dt_util.utcnow())
            self._unsubscribers.append(
                connection.add_dashboard_listener(
                    lambda _data, connection=connection: self._handle_dashboard(connection)
                )
            )
        return state

    @callback
    def add_listener(self, connection: ValveConnection, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Subscribe to the valve's maintenance changes; return a remover."""
        listeners = self.state(connection).listeners
        listeners.append(listener)

        def _remove() -> None:
            with suppress(ValueError):
                listeners.remove(listener)

        return _remove

    @callback
    def _notify(self, state: ValveMaintenanceState) -> None:
        for listener in list(state.listeners):
            listener()

    @callback
    def _handle_dashboard(self, connection: ValveConnection) -> None:
        """Clear recovery once a reading newer than the failure arrives."""
        state = self._states.get(connection.address)
        last_success = connection.last_success
        if (
            state is None or not state.recovery_required or last_success is None
            or state.recovery_since is None or last_success <= state.recovery_since
        ):
            return
        _LOGGER.info("Valve %s Dashboard communication recovered", connection.address)
        state.recovery_required = False
        state.recovery_since = None
        self._notify(state)

    @callback
    def _handle_watchdog_interval(self, _now: datetime) -> None:
        if self._entry.pref_disable_polling:
            # HA's "Enable polling for changes" is off: start no Bluetooth
            # traffic on our own. Manual refreshes still work.
            return
        for connection in list(self._connections.get_connections()):
            self.schedule_recovery_check(connection)

    @callback
    def schedule_recovery_check(self, connection: ValveConnection) -> None:
        """Start one watchdog evaluation unless one is already running."""
        task = self._tasks.get(connection.address)
        if self._unloaded or (task is not None and not task.done()):
            return
        self._tasks[connection.address] = self._entry.async_create_background_task(
            self._hass,
            self.async_check_recovery(connection),
            f"chandler_legacy_view watchdog {connection.address}",
        )

    async def async_check_recovery(self, connection: ValveConnection) -> None:
        """Try ordinary refreshes before reporting that recovery is required."""
        state = self.state(connection)
        if self._unloaded or state.recovery_required:
            return
        timeout = self.stale_after(connection)
        address = connection.address

        def stale() -> bool:
            return dashboard_is_stale(
                connection.last_success, state.monitoring_started, dt_util.utcnow(), timeout
            )

        if not stale():
            return
        if connection.available and cycle_is_active(connection.dashboard_data):
            _LOGGER.warning(
                "Valve %s Dashboard data is stale, but recovery is deferred because "
                "the last known cycle is active", address,
            )
            return

        async def attempt(number: int) -> bool:
            if self._unloaded:
                return False
            _LOGGER.warning(
                "Valve %s Dashboard data is stale; refresh attempt %s of %s",
                address, number, RECOVERY_REFRESH_ATTEMPTS,
            )
            try:
                await connection.async_refresh()
            except Exception as err:  # noqa: BLE001 - any failure is one failed attempt
                _LOGGER.warning(
                    "Valve %s watchdog refresh attempt %s failed: %s", address, number, err
                )
            return not stale()

        succeeded = await run_refresh_attempts(attempt)
        if self._unloaded:
            return
        if succeeded is not None:
            _LOGGER.info("Valve %s watchdog refresh succeeded on attempt %s", address, succeeded)
            return
        _LOGGER.error(
            "Valve %s did not respond to %s refresh attempts; external recovery is "
            "required after %s minutes without Dashboard data",
            address, RECOVERY_REFRESH_ATTEMPTS, int(timeout.total_seconds() // 60),
        )
        state.recovery_required = True
        state.recovery_since = dt_util.utcnow()
        self._notify(state)

    @callback
    def _handle_clock_interval(self, _now: datetime) -> None:
        if self._entry.pref_disable_polling:
            return
        for connection in list(self._connections.get_connections()):
            if not is_confirmed_evb019(connection):
                continue
            task = self._clock_tasks.get(connection.address)
            if self._unloaded or (task is not None and not task.done()):
                continue
            self._clock_tasks[connection.address] = self._entry.async_create_background_task(
                self._hass,
                self.async_check_clock(connection),
                f"chandler_legacy_view clock {connection.address}",
            )

    async def async_check_clock(self, connection: ValveConnection) -> None:
        """Refresh, then set the valve clock if it drifted past the limit."""
        state = self.state(connection)
        if (
            self._unloaded or state.recovery_required or not connection.available
            or cycle_is_active(connection.dashboard_data)
        ):
            return
        try:
            await connection.async_refresh()
        except Exception as err:  # noqa: BLE001 - try again on the next interval
            _LOGGER.debug("Unable to refresh valve %s for clock maintenance: %s",
                          connection.address, err)
            return
        dashboard = connection.dashboard_data
        if dashboard is None or cycle_is_active(dashboard):
            return
        if dashboard.time_hour is None or dashboard.time_minute is None or dashboard.is_pm is None:
            return
        drift = clock_drift_minutes(
            dashboard.time_hour, dashboard.time_minute, dashboard.is_pm, dt_util.now()
        )
        if drift is None or drift <= CLOCK_DRIFT_LIMIT_MINUTES:
            return
        _LOGGER.info(
            "Valve %s clock differs from Home Assistant by %s minutes; synchronizing",
            connection.address, drift,
        )
        try:
            await self.async_sync_clock(connection)
        except Exception as err:  # noqa: BLE001 - try again on the next interval
            _LOGGER.warning("Unable to synchronize valve %s clock: %s", connection.address, err)

    async def async_sync_clock(self, connection: ValveConnection) -> None:
        """Set the valve clock now and record the time of the successful write."""
        await connection.async_set_clock()
        state = self.state(connection)
        state.last_clock_sync = dt_util.utcnow()
        self._notify(state)
