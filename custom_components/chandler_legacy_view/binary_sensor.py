"""Binary sensor platform for Chandler Legacy water system valves."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .connection import ValveConnection
from .connection_entity import ValveConnectionEntity, async_add_connection_entities
from .cycle_entity import ValveCycleBinarySensor, async_add_cycle_entities
from .discovery import ValveDiscoveryChange, ValveDiscoveryManager
from .entity import (
    ChandlerValveEntity,
    _VALVE_SERIES_EVB034_DISPLAY,
    _VALVE_SERIES_EBX044_DISPLAY,
    _bypass_status_display,
    _can_report_low_salt,
    advertisement_is_clack_valve,
    _salt_sensor_status_display,
    _valve_error_display,
    _valve_series_display,
    _water_status_display,
    format_firmware_version,
    valve_error_active,
)
from .maintenance import RECOVERY_REFRESH_ATTEMPTS, ValveMaintenance
from .models import ValveAdvertisement
from .runtime import ChandlerConfigEntry

# Entities are pushed by discovery and connection updates; none polls, so
# there is no update for Home Assistant to limit.
PARALLEL_UPDATES = 0


class ValvePresenceBinarySensor(ChandlerValveEntity, BinarySensorEntity):
    """Represent the presence of a water system valve detected via Bluetooth."""

    _attr_device_class = BinarySensorDeviceClass.PRESENCE
    _attr_name = "Presence"
    # These follow the valve clock, signal strength, and session counter, so
    # most advertisements change them. Recording them would store another
    # attribute set in the history database each minute for every valve.
    _unrecorded_attributes = frozenset(
        {"rssi", "connection_counter", "valve_time_hours", "valve_time_minutes"}
    )

    def __init__(self, advertisement: ValveAdvertisement) -> None:
        super().__init__(advertisement)
        self._attr_is_on = True
        self._attr_available = True

    @callback
    def async_handle_bluetooth_update(
        self, advertisement: ValveAdvertisement, change: ValveDiscoveryChange
    ) -> None:
        """Handle updates from the Bluetooth discovery manager."""

        if change is ValveDiscoveryChange.UNAVAILABLE:
            self._attr_is_on = False
            self._attr_available = False
        else:
            self._attr_is_on = True
            self.async_update_from_advertisement(advertisement)
            self._attr_available = True
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> Mapping[str, int | str]:
        """Provide metadata about the most recent advertisement."""

        attributes: dict[str, int | str] = {}
        is_clack_valve = advertisement_is_clack_valve(self._advertisement)
        if self._advertisement.is_clack_valve is not None:
            attributes["is_clack_valve"] = is_clack_valve
        if self._advertisement.clack_firmware_version is not None:
            attributes["clack_firmware_version"] = self._advertisement.clack_firmware_version
        can_report_low_salt = _can_report_low_salt(self._advertisement.name)
        if self._advertisement.rssi is not None:
            attributes["rssi"] = self._advertisement.rssi
        if self._advertisement.name:
            attributes["advertised_name"] = self._advertisement.name
        formatted_version = format_firmware_version(self._advertisement)
        if formatted_version:
            attributes["firmware_version"] = formatted_version
        if self._advertisement.connection_counter is not None:
            attributes["connection_counter"] = self._advertisement.connection_counter
        if self._advertisement.bootloader_version is not None:
            attributes["bootloader_version"] = self._advertisement.bootloader_version
        if self._advertisement.radio_protocol_version is not None:
            attributes["radio_protocol_version"] = (
                self._advertisement.radio_protocol_version
            )
        if can_report_low_salt and self._advertisement.salt_sensor_status is not None:
            salt_display = _salt_sensor_status_display(
                self._advertisement.salt_sensor_status
            )
            if salt_display is not None:
                attributes["salt_sensor_status"] = salt_display
        if self._advertisement.water_status is not None:
            water_display = _water_status_display(self._advertisement.water_status)
            if water_display is not None:
                attributes["water_status"] = water_display
        if self._advertisement.bypass_status is not None:
            bypass_display = _bypass_status_display(
                self._advertisement.bypass_status
            )
            if bypass_display is not None:
                attributes["bypass_status"] = bypass_display
        if self._advertisement.valve_error is not None:
            error_display = _valve_error_display(
                self._advertisement.valve_error,
                is_clack_valve,
                self._advertisement.valve_error_raw,
            )
            if error_display is not None:
                attributes["valve_error"] = error_display
        if self._advertisement.valve_time_hours is not None:
            attributes["valve_time_hours"] = self._advertisement.valve_time_hours
        if self._advertisement.valve_time_minutes is not None:
            attributes["valve_time_minutes"] = self._advertisement.valve_time_minutes
        if self._advertisement.valve_type is not None:
            attributes["valve_type"] = self._advertisement.valve_type
        if self._advertisement.valve_series_version is not None:
            attributes["valve_series_version"] = (
                self._advertisement.valve_series_version
            )
            evb034_display = _valve_series_display(
                _VALVE_SERIES_EVB034_DISPLAY, self._advertisement.valve_series_version
            )
            if evb034_display is not None:
                attributes["valve_series_version_evb034_display"] = evb034_display
            ebx044_display = _valve_series_display(
                _VALVE_SERIES_EBX044_DISPLAY, self._advertisement.valve_series_version
            )
            if ebx044_display is not None:
                attributes["valve_series_version_ebx044_display"] = ebx044_display
        return attributes


class ValveBypassBinarySensor(ChandlerValveEntity, BinarySensorEntity):
    """Represent the bypass status reported by a water system valve."""

    _attr_name = "Bypass"

    def __init__(self, advertisement: ValveAdvertisement) -> None:
        super().__init__(advertisement)
        self._attr_unique_id = f"{advertisement.address}_bypass"
        self._attr_available = True
        self._update_from_advertisement(advertisement)

    def _update_from_advertisement(self, advertisement: ValveAdvertisement) -> None:
        """Update the entity state from the provided advertisement."""

        status = advertisement.bypass_status
        if status is None or status < 0:
            self._attr_is_on = None
        else:
            self._attr_is_on = status == 1

    def async_update_from_advertisement(self, advertisement: ValveAdvertisement) -> None:
        """Store advertisement details and refresh the current state."""

        super().async_update_from_advertisement(advertisement)
        self._update_from_advertisement(advertisement)

    @callback
    def async_handle_bluetooth_update(
        self, advertisement: ValveAdvertisement, change: ValveDiscoveryChange
    ) -> None:
        """Handle updates from the Bluetooth discovery manager."""

        if change is ValveDiscoveryChange.UNAVAILABLE:
            self._attr_available = False
        else:
            self.async_update_from_advertisement(advertisement)
            self._attr_available = True
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> Mapping[str, str]:
        """Expose the textual bypass status alongside the binary state."""

        attributes: dict[str, str] = {}
        bypass_display = _bypass_status_display(self._advertisement.bypass_status)
        if bypass_display is not None:
            attributes["bypass_status"] = bypass_display
        return attributes


class ValveSaltBinarySensor(ChandlerValveEntity, BinarySensorEntity):
    """Represent the salt status reported by a water system valve."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_name = "Low salt"

    def __init__(self, advertisement: ValveAdvertisement) -> None:
        super().__init__(advertisement)
        self._attr_unique_id = f"{advertisement.address}_salt"
        self._attr_available = True
        self._update_from_advertisement(advertisement)

    def _update_from_advertisement(self, advertisement: ValveAdvertisement) -> None:
        """Update the entity state from the provided advertisement."""

        status = advertisement.salt_sensor_status
        if status is None or status < 0:
            self._attr_is_on = None
        else:
            self._attr_is_on = status == 1

    def async_update_from_advertisement(self, advertisement: ValveAdvertisement) -> None:
        """Store advertisement details and refresh the current state."""

        super().async_update_from_advertisement(advertisement)
        self._update_from_advertisement(advertisement)

    @callback
    def async_handle_bluetooth_update(
        self, advertisement: ValveAdvertisement, change: ValveDiscoveryChange
    ) -> None:
        """Handle updates from the Bluetooth discovery manager."""

        if change is ValveDiscoveryChange.UNAVAILABLE:
            self._attr_available = False
        else:
            self.async_update_from_advertisement(advertisement)
            self._attr_available = True
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> Mapping[str, str]:
        """Expose the textual salt status alongside the binary state."""

        attributes: dict[str, str] = {}
        salt_display = _salt_sensor_status_display(
            self._advertisement.salt_sensor_status
        )
        if salt_display is not None:
            attributes["salt_sensor_status"] = salt_display
        return attributes


class ValveErrorBinarySensor(ChandlerValveEntity, BinarySensorEntity):
    """Report any decoded or unknown raw valve error as a problem."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_name = "Valve error"

    def __init__(self, advertisement: ValveAdvertisement) -> None:
        super().__init__(advertisement)
        self._attr_unique_id = f"{advertisement.address}_valve_error"
        self._attr_available = True
        self._update_from_advertisement(advertisement)

    def _update_from_advertisement(self, advertisement: ValveAdvertisement) -> None:
        """Update the problem state from the decoded and raw error values."""

        self._attr_is_on = valve_error_active(
            advertisement.valve_error, advertisement.valve_error_raw
        )

    def async_update_from_advertisement(self, advertisement: ValveAdvertisement) -> None:
        """Store advertisement details and refresh the error state."""

        super().async_update_from_advertisement(advertisement)
        self._update_from_advertisement(advertisement)

    @callback
    def async_handle_bluetooth_update(
        self, advertisement: ValveAdvertisement, change: ValveDiscoveryChange
    ) -> None:
        """Handle updates from the Bluetooth discovery manager."""

        if change is ValveDiscoveryChange.UNAVAILABLE:
            self._attr_available = False
        else:
            self.async_update_from_advertisement(advertisement)
            self._attr_available = True
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> Mapping[str, int | str]:
        """Expose the app's decoded text and the raw protocol values."""

        attributes: dict[str, int | str] = {}
        display = _valve_error_display(
            self._advertisement.valve_error,
            advertisement_is_clack_valve(self._advertisement),
            self._advertisement.valve_error_raw,
        )
        if display is not None:
            attributes["valve_error"] = display
        if self._advertisement.valve_error is not None:
            attributes["valve_error_code"] = self._advertisement.valve_error
        if self._advertisement.valve_error_raw is not None:
            attributes["valve_error_raw"] = self._advertisement.valve_error_raw
        return attributes


class ValveRecoveryRequiredBinarySensor(ValveConnectionEntity, BinarySensorEntity):
    """Turn on when the watchdog's own refresh attempts could not reach the valve.

    It stays available while the valve is out of range, because that is when
    an automation needs it to restart a Bluetooth proxy or the valve.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection,
        maintenance: ValveMaintenance,
    ) -> None:
        """Keep the fork's unique ID so existing automations still resolve."""
        super().__init__(advertisement, connection, "recovery_required", "Recovery required")
        self._maintenance = maintenance

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self._maintenance.state(self._connection).recovery_required

    @property
    def extra_state_attributes(self) -> Mapping[str, int | str]:
        attributes: dict[str, int | str] = {
            "watchdog_timeout_minutes": int(
                self._maintenance.watchdog_timeout.total_seconds() // 60
            ),
            "recovery_refresh_attempts": RECOVERY_REFRESH_ATTEMPTS,
        }
        if (last_success := self._connection.last_success) is not None:
            attributes["last_successful_update"] = last_success.isoformat()
        return attributes

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._maintenance.add_listener(self._connection, self._publish))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ChandlerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up valve presence binary sensors from a config entry."""

    async_add_cycle_entities(
        hass, entry, async_add_entities,
        lambda adv, conn: [
            ValveCycleBinarySensor(adv, conn, "active", "regeneration_active", "Regeneration/backwash active"),
            ValveCycleBinarySensor(adv, conn, "moving", "valve_moving", "Valve moving"),
            ValveCycleBinarySensor(adv, conn, "soaking", "brine_soak_active", "Brine soak active"),
            ValveCycleBinarySensor(adv, conn, "aerating", "aeration_active", "Aeration active"),
        ],
    )
    entry_data = entry.runtime_data
    maintenance: ValveMaintenance = entry_data.maintenance
    async_add_connection_entities(
        hass, entry, async_add_entities,
        lambda adv, conn: [ValveRecoveryRequiredBinarySensor(adv, conn, maintenance)],
    )
    manager: ValveDiscoveryManager = entry_data.discovery_manager
    entities: dict[str, dict[str, ChandlerValveEntity]] = {}

    def _ensure_entities_for_advertisement(
        advertisement: ValveAdvertisement,
    ) -> tuple[dict[str, ChandlerValveEntity], list[ChandlerValveEntity]]:
        """Return existing entities and any newly created ones for an address."""

        device_entities = entities.get(advertisement.address)
        if device_entities is None:
            device_entities = {}
            entities[advertisement.address] = device_entities

        new_entities: list[ChandlerValveEntity] = []

        def _get_or_create(
            key: str, factory: Callable[[], ChandlerValveEntity]
        ) -> ChandlerValveEntity:
            entity = device_entities.get(key)
            if entity is None:
                entity = factory()
                entity.async_set_via_device_id(entry_data.discovery_device_id)
                device_entities[key] = entity
                new_entities.append(entity)
            return entity

        _get_or_create(
            "presence", lambda: ValvePresenceBinarySensor(advertisement)
        )
        _get_or_create("bypass", lambda: ValveBypassBinarySensor(advertisement))
        _get_or_create("valve_error", lambda: ValveErrorBinarySensor(advertisement))

        if _can_report_low_salt(advertisement.name):
            _get_or_create("salt", lambda: ValveSaltBinarySensor(advertisement))

        return device_entities, new_entities

    initial_entities: list[ChandlerValveEntity] = []
    for advertisement in manager.devices.values():
        _, new_entities = _ensure_entities_for_advertisement(advertisement)
        initial_entities.extend(new_entities)

    if initial_entities:
        async_add_entities(initial_entities)

    @callback
    def _handle_discovery(
        advertisement: ValveAdvertisement, change: ValveDiscoveryChange
    ) -> None:
        if change is ValveDiscoveryChange.UNAVAILABLE:
            device_entities = entities.get(advertisement.address)
            if device_entities is None:
                return
            for entity in device_entities.values():
                entity.async_handle_bluetooth_update(advertisement, change)
            return

        device_entities, new_entities = _ensure_entities_for_advertisement(
            advertisement
        )
        if new_entities:
            async_add_entities(new_entities)
        for entity in device_entities.values():
            entity.async_handle_bluetooth_update(advertisement, change)

    remove_listener = manager.async_add_listener(_handle_discovery)
    entry.async_on_unload(remove_listener)
