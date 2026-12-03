"""Regeneration and backwash action buttons for Chandler valves."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .connection import ValveConnection
from .connection_entity import (
    ValveConnectionEntity,
    async_add_connection_entities,
    is_confirmed_evb019,
)
from .cycle import CycleAction, supports_soak
from .cycle_entity import ValveCycleEntity, async_add_cycle_entities
from .maintenance import ValveMaintenance
from .models import ValveAdvertisement
from .runtime import ChandlerConfigEntry

# Each valve connection already serializes its own Bluetooth commands. A
# platform-wide limit would make a slow command on one valve delay commands
# to the others.
PARALLEL_UPDATES = 0


class ValveCycleButton(ValveCycleEntity, ButtonEntity):
    """Submit exactly one identified cycle action when pressed."""

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection, action: CycleAction
    ) -> None:
        """Bind a start, advance, or next-scheduled-time action to the valve."""
        super().__init__(advertisement, connection, action.value, "Advance to next cycle step")
        self._action = action

    @property
    def name(self) -> str:
        """Use the program's Regenerate or Backwash wording for start and schedule."""
        if self._action is CycleAction.ADVANCE:
            return self._attr_name
        verb = "Regenerate" if supports_soak(self._connection.entity_capabilities) else "Backwash"
        suffix = "now" if self._action is CycleAction.START else "at next scheduled time"
        return f"{verb} {suffix}"

    @property
    def supported(self) -> bool:
        """Keep the button limited to applicable valve programs."""
        return super().supported and self._connection.cycle_action_supported(self._action)

    @property
    def available(self) -> bool:
        """Show eligibility from the last confirmed cycle, pending a fresh check."""
        return self.supported and self._connection.cycle_action_available(self._action)

    async def async_added_to_hass(self) -> None:
        """Refresh button availability when authentication lockout changes."""
        await super().async_added_to_hass()
        self.async_on_remove(self._connection.add_authentication_listener(self._publish))

    async def async_press(self) -> None:
        """Send the button's action, propagating rejection or exchange errors."""
        await self._connection.async_cycle_action(self._action)


class ValveRefreshButton(ValveConnectionEntity, ButtonEntity):
    """Request an immediate, validated Dashboard read."""

    def __init__(self, advertisement: ValveAdvertisement, connection: ValveConnection) -> None:
        """Keep the fork's unique ID so existing automations still resolve."""
        super().__init__(advertisement, connection, "refresh_now", "Refresh now")

    async def async_press(self) -> None:
        """Refresh now, propagating unavailable, lockout, and read errors."""
        await self._connection.async_refresh()


class ValveSyncTimeButton(ValveConnectionEntity, ButtonEntity):
    """Set an EVB019 valve's clock to Home Assistant's local time."""

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection,
        maintenance: ValveMaintenance,
    ) -> None:
        """Keep the fork's unique ID so existing automations still resolve."""
        super().__init__(advertisement, connection, "sync_time", "Sync time")
        self._maintenance = maintenance

    @property
    def supported(self) -> bool:
        return is_confirmed_evb019(self._connection)

    @property
    def available(self) -> bool:
        return super().available and not self._connection.authentication_lockout

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._connection.add_authentication_listener(self._publish))

    async def async_press(self) -> None:
        """Write the clock, propagating unavailable, lockout, and write errors."""
        await self._maintenance.async_sync_clock(self._connection)


async def async_setup_entry(
    hass: HomeAssistant, entry: ChandlerConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Register supported operation buttons on each valve device."""
    async_add_cycle_entities(
        hass, entry, async_add_entities,
        lambda advertisement, connection: [
            ValveCycleButton(advertisement, connection, action) for action in CycleAction
        ],
    )
    async_add_connection_entities(
        hass, entry, async_add_entities,
        lambda advertisement, connection: [ValveRefreshButton(advertisement, connection)],
    )
    maintenance: ValveMaintenance = entry.runtime_data.maintenance
    async_add_connection_entities(
        hass, entry, async_add_entities,
        lambda advertisement, connection: [
            ValveSyncTimeButton(advertisement, connection, maintenance)
        ],
    )
