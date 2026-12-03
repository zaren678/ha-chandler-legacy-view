"""Dashboard watchdog recovery for Chandler valves.

When no validated Dashboard reading arrives for the configured timeout, the
watchdog tries a few ordinary refreshes. If they all fail, it turns on the
valve's Recovery Required sensor so an automation can restart a Bluetooth
proxy or power-cycle the valve. The next validated reading clears it.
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
from .const import CONF_WATCHDOG_TIMEOUT_MINUTES
from .freshness import RECOVERY_ALLOWANCE
from .models import ValveDashboardData

_LOGGER = logging.getLogger(__name__)

WATCHDOG_CHECK_INTERVAL = timedelta(minutes=5)
DEFAULT_WATCHDOG_TIMEOUT_MINUTES = 35
MIN_WATCHDOG_TIMEOUT_MINUTES = 20
MAX_WATCHDOG_TIMEOUT_MINUTES = 1440
RECOVERY_REFRESH_ATTEMPTS = 3
RECOVERY_REFRESH_RETRY_DELAY_SECONDS = 30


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
        self._unsubscribers: list[CALLBACK_TYPE] = []
        self._unloaded = False

    @callback
    def async_setup(self) -> None:
        """Start the periodic watchdog."""
        self._unsubscribers.append(
            async_track_time_interval(
                self._hass, self._handle_watchdog_interval, WATCHDOG_CHECK_INTERVAL
            )
        )

    async def async_unload(self) -> None:
        """Stop checks and drop listeners."""
        self._unloaded = True
        while self._unsubscribers:
            self._unsubscribers.pop()()
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()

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
