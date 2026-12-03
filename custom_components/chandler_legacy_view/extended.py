"""Schedule EVB019 Advanced Settings and Status and History reads.

Each read opens its own short Bluetooth session, so the Dashboard poll is
never delayed by them. A valve is read only while at least one enabled entity
needs that response: the entities are disabled by default, so installations
that do not use them see no extra Bluetooth traffic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from .connection import ValveConnection, ValveConnectionManager
from .connection_entity import is_confirmed_evb019
from .extended_data import ValveAdvancedSettingsData, ValveHistoryData
from .maintenance import cycle_is_active

_LOGGER = logging.getLogger(__name__)


class ExtendedReading(StrEnum):
    """The two optional EVB019 responses."""

    ADVANCED_SETTINGS = "advanced_settings"
    HISTORY = "history"


INTERVALS = {
    ExtendedReading.ADVANCED_SETTINGS: timedelta(hours=1),
    ExtendedReading.HISTORY: timedelta(hours=6),
}
# After an entity first needs a reading, wait so the Dashboard poll goes first.
INITIAL_DELAYS = {ExtendedReading.ADVANCED_SETTINGS: 15, ExtendedReading.HISTORY: 45}
STARTUP_RETRY_SECONDS = 60


@dataclass
class ValveExtendedState:
    """Latest responses for one valve; listeners take no arguments."""

    advanced: ValveAdvancedSettingsData | None = None
    advanced_defaults: ValveAdvancedSettingsData | None = None
    history: ValveHistoryData | None = None
    history_updated: datetime | None = None
    interest: dict[ExtendedReading, int] = field(default_factory=dict)
    listeners: list[Callable[[], None]] = field(default_factory=list)


class ValveExtendedData:
    """Read the optional responses for every valve of one config entry."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, connections: ValveConnectionManager
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._connections = connections
        self._states: dict[str, ValveExtendedState] = {}
        self._tasks: dict[tuple[str, ExtendedReading], asyncio.Task[None]] = {}
        self._unsubscribers: list[CALLBACK_TYPE] = []
        self._unloaded = False

    @callback
    def async_setup(self) -> None:
        """Start the periodic reads."""
        for kind, interval in INTERVALS.items():
            self._unsubscribers.append(async_track_time_interval(
                self._hass, callback(lambda _now, kind=kind: self._handle_interval(kind)), interval,
            ))

    async def async_unload(self) -> None:
        """Stop reads and drop listeners."""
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

    def existing_state(self, address: str) -> ValveExtendedState | None:
        """Return the valve's state without creating it, or None if never used."""
        return self._states.get(address)

    def state(self, address: str) -> ValveExtendedState:
        """Return the valve's state, creating it on first use."""
        return self._states.setdefault(address, ValveExtendedState())

    @callback
    def add_listener(
        self, connection: ValveConnection, kind: ExtendedReading, listener: Callable[[], None]
    ) -> CALLBACK_TYPE:
        """Register an enabled entity's interest in a reading; return a remover."""
        state = self.state(connection.address)
        state.listeners.append(listener)
        first = state.interest.get(kind, 0) == 0
        state.interest[kind] = state.interest.get(kind, 0) + 1
        if first and not self._unloaded:
            self._unsubscribers.append(async_call_later(
                self._hass, INITIAL_DELAYS[kind],
                callback(lambda _now: self.schedule_read(connection, kind)),
            ))

        def _remove() -> None:
            with suppress(ValueError):
                state.listeners.remove(listener)
            state.interest[kind] = max(0, state.interest.get(kind, 0) - 1)

        return _remove

    @callback
    def _handle_interval(self, kind: ExtendedReading) -> None:
        if self._entry.pref_disable_polling:
            return
        for connection in list(self._connections.get_connections()):
            self.schedule_read(connection, kind)

    @callback
    def schedule_read(self, connection: ValveConnection, kind: ExtendedReading) -> None:
        """Start one read when an entity needs it and the valve can answer."""
        state = self._states.get(connection.address)
        key = (connection.address, kind)
        task = self._tasks.get(key)
        if (
            self._unloaded or state is None or not state.interest.get(kind)
            or (task is not None and not task.done())
        ):
            return
        if self._hass.state is not CoreState.running:
            # Like the Dashboard poll, open no connections during startup.
            self._unsubscribers.append(async_call_later(
                self._hass, STARTUP_RETRY_SECONDS,
                callback(lambda _now: self.schedule_read(connection, kind)),
            ))
            return
        if (
            not connection.available or not is_confirmed_evb019(connection)
            or connection.authentication_lockout or cycle_is_active(connection.dashboard_data)
        ):
            # A read would end a persistent session used to watch the cycle.
            return
        self._tasks[key] = self._entry.async_create_background_task(
            self._hass, self.async_read(connection, kind),
            f"chandler_legacy_view {kind} {connection.address}",
        )

    async def async_read(self, connection: ValveConnection, kind: ExtendedReading) -> None:
        """Read one response now and publish it; failures wait for the next interval."""
        state = self.state(connection.address)
        try:
            if kind is ExtendedReading.ADVANCED_SETTINGS:
                data = await connection.async_read_advanced_settings()
                state.advanced = data
                if state.advanced_defaults is None:
                    # The app has no factory-default packet; keep the first
                    # read as a reference value, as the fork did.
                    state.advanced_defaults = data
            else:
                state.history = await connection.async_read_status_and_history()
                state.history_updated = dt_util.utcnow()
        except Exception as err:  # noqa: BLE001 - try again on the next interval
            _LOGGER.debug("Valve %s %s read failed: %s", connection.address, kind, err)
            return
        _LOGGER.debug("Valve %s %s read succeeded", connection.address, kind)
        for listener in list(state.listeners):
            listener()
