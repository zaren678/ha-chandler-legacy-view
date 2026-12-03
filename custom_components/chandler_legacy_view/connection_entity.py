"""Per-valve entities that act on, or report about, a valve connection."""

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .connection import ValveConnection
from .cycle_entity import async_add_cycle_entities
from .entity import ChandlerValveEntity
from .models import ValveAdvertisement


def is_confirmed_evb019(connection: ValveConnection) -> bool:
    """Return whether DeviceList or a complete broadcast identified an EVB019.

    Advanced Settings, Status and History, Set Time, and the clock and
    recovery maintenance use EVB019 Dashboard framing. Short broadcasts carry
    no firmware, so entities wait for confirmed identity instead of being
    registered for an EVB034 that would then never support them.
    """
    firmware = connection.entity_capabilities.firmware_version
    return firmware is not None and 0 < firmware < 600


class ValveConnectionEntity(ChandlerValveEntity):
    """Bind a stable unique ID and name to one valve connection."""

    def __init__(self, advertisement: ValveAdvertisement, connection: ValveConnection,
                 suffix: str, name: str) -> None:
        """Store the connection; subscriptions start when HA adds the entity."""
        super().__init__(advertisement)
        self._connection = connection
        self._attr_unique_id = f"{advertisement.address}_{suffix}"
        self._attr_name = name

    @property
    def supported(self) -> bool:
        """Return whether the identified valve supports this entity."""
        return True

    @property
    def available(self) -> bool:
        """Require Bluetooth presence and support."""
        return self._connection.available and self.supported

    async def async_added_to_hass(self) -> None:
        """Publish again when the valve's identified capabilities change."""
        await super().async_added_to_hass()
        self.async_on_remove(self._connection.add_capability_listener(self._publish))

    @callback
    def _publish(self, *_args) -> None:
        if self.hass is not None and self.platform is not None:
            self.async_write_ha_state()

    @callback
    def async_handle_discovery(self, advertisement: ValveAdvertisement) -> None:
        """Update device metadata and publish Bluetooth availability."""
        self.async_update_from_advertisement(advertisement)
        self._publish()


ConnectionEntities = Callable[[ValveAdvertisement, ValveConnection], list[ValveConnectionEntity]]


@callback
def async_add_connection_entities(hass: HomeAssistant, entry: ConfigEntry,
                                  add_entities: AddEntitiesCallback,
                                  create_entities: ConnectionEntities) -> None:
    """Add each valve's entities once they report support.

    Upstream's cycle registration is not specific to cycle entities: it
    creates one set per valve, adds each entity when ``supported`` first
    holds, and forwards discovery updates. Reuse it rather than repeat the
    per-platform discovery bookkeeping.
    """
    async_add_cycle_entities(hass, entry, add_entities, create_entities)
