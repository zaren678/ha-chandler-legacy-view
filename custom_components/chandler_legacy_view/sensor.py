"""Sensor platform for Chandler Legacy View valves."""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)

# Preserve the valve hardness unit as grains per gallon in HA's sensor state.
WATER_HARDNESS_GRAINS_PER_GALLON = "grains_per_gallon"
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    DATA_CONNECTION_MANAGER,
    DATA_DISCOVERY_DEVICE_ID,
    DATA_DISCOVERY_MANAGER,
    DATA_EXTENDED,
    DATA_MAINTENANCE,
    DOMAIN,
)
from .connection import ValveConnection, ValveConnectionManager
from .connection_entity import (
    ValveConnectionEntity,
    async_add_connection_entities,
    is_confirmed_evb019,
)
from .cycle_entity import ValveCurrentCycleSensor, ValveCycleTimeSensor, async_add_cycle_entities
from .discovery import ValveDiscoveryChange, ValveDiscoveryManager
from .entity import ChandlerValveEntity
from .extended import ExtendedReading, ValveExtendedData, ValveExtendedState
from .maintenance import ValveMaintenance
from .models import ValveAdvertisement, ValveCapabilities, ValveDashboardData

_LOGGER = logging.getLogger(__name__)


class ValveDashboardSensor(ChandlerValveEntity, SensorEntity):
    """Base class for sensors driven by dashboard packet updates."""

    _attr_available = True

    async def async_update(self) -> None:
        """A selected reading refreshes all shared valve readings."""
        await self._connection.async_refresh()

    async def async_update_ha_state(self, force_refresh: bool = False) -> None:
        """Publish state, propagating explicitly requested refresh failures to HA."""
        # HA's default implementation catches async_update errors and only
        # logs them. The explicit action must report an unsuccessful refresh
        # to the calling automation instead of implying that it completed.
        if force_refresh:
            await self.async_update()
            self.async_write_ha_state()
        else:
            await super().async_update_ha_state(force_refresh)

    def __init__(
        self,
        advertisement: ValveAdvertisement,
        connection: ValveConnection,
        *,
        unique_id_suffix: str,
    ) -> None:
        super().__init__(advertisement)
        self._attr_unique_id = f"{advertisement.address}_{unique_id_suffix}"
        self._freshness_key = unique_id_suffix
        self._connection = connection
        self._bluetooth_available = connection.available
        self._remove_dashboard_listener: CALLBACK_TYPE | None = None
        self._remove_capability_listener: CALLBACK_TYPE | None = None
        self._update_from_dashboard(connection.dashboard_data, write_state=False)

    async def async_added_to_hass(self) -> None:
        """Subscribe to dashboard updates only when the entity is enabled."""

        await super().async_added_to_hass()
        self._update_from_dashboard(self._connection.dashboard_data, write_state=False)
        self._remove_dashboard_listener = self._connection.add_dashboard_listener(
            self._handle_dashboard_update
        )
        self._remove_capability_listener = self._connection.add_capability_listener(
            self._handle_capability_update
        )
        self.async_on_remove(self._connection.add_freshness_listener(self._handle_capability_update))

    @callback
    def async_handle_bluetooth_update(
        self, advertisement: ValveAdvertisement, change: ValveDiscoveryChange
    ) -> None:
        """Handle Bluetooth discovery updates for this valve."""

        if change is ValveDiscoveryChange.UNAVAILABLE:
            self._bluetooth_available = False
        else:
            self.async_update_from_advertisement(advertisement)
            self._bluetooth_available = True
        self._update_availability()

        if self.hass is not None:
            self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Clean up listeners when the entity is removed."""

        await super().async_will_remove_from_hass()
        if self._remove_dashboard_listener is not None:
            self._remove_dashboard_listener()
            self._remove_dashboard_listener = None
        if self._remove_capability_listener is not None:
            self._remove_capability_listener()
            self._remove_capability_listener = None

    @classmethod
    def supports(cls, capabilities: ValveCapabilities) -> bool:
        """Return whether confirmed capabilities permit this Dashboard row.

        Common rows apply even before identification. This check is independent
        of Bluetooth reachability and reading freshness.
        """

        return True

    def _update_availability(self) -> None:
        self._attr_available = (
            self._bluetooth_available and self.supports(self._connection.entity_capabilities)
            and self._connection.reading_is_current(self._freshness_key)
        )

    @callback
    def _handle_capability_update(self) -> None:
        """Recheck support even when DeviceList cannot yield a Dashboard reading."""

        self._update_availability()
        if self.hass is not None:
            self.async_write_ha_state()

    def _update_from_dashboard(
        self, dashboard: ValveDashboardData | None, *, write_state: bool
    ) -> None:
        """Update the native value from dashboard data."""

        self._attr_native_value = self._extract_native_value(dashboard)
        self._update_availability()
        if write_state and self.hass is not None:
            self.async_write_ha_state()

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> object | None:
        """Return the sensor's value derived from dashboard data."""

        raise NotImplementedError

    @callback
    def _handle_dashboard_update(
        self, dashboard: ValveDashboardData | None
    ) -> None:
        """Handle updates from the dashboard poller."""

        self._update_from_dashboard(dashboard, write_state=True)


class ValvePresentFlowSensor(ValveDashboardSensor):
    """Represent the present flow rate reported by a valve dashboard packet."""

    _attr_name = "Present flow"
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.GALLONS_PER_MINUTE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="present_flow",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> float | None:
        if dashboard is None:
            return None
        return dashboard.present_flow


class ValveWaterHardnessSensor(ValveDashboardSensor):
    """Represent the configured water hardness reported by a valve."""

    _attr_name = "Water hardness"
    _attr_native_unit_of_measurement = WATER_HARDNESS_GRAINS_PER_GALLON
    _attr_state_class = SensorStateClass.MEASUREMENT

    @classmethod
    def supports(cls, capabilities: ValveCapabilities) -> bool:
        """Require a confirmed metered softener or twin."""
        return capabilities.is_metered_softener is True

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="water_hardness",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> int | None:
        if dashboard is None:
            return None
        return dashboard.water_hardness


class ValveTimeOfDaySensor(ValveDashboardSensor):
    """Represent the current valve time reported by the dashboard."""

    _attr_name = "Time of day"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="time_of_day",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> object | None:
        if dashboard is None:
            return None
        hour_value = dashboard.time_hour
        minute = dashboard.time_minute
        if hour_value is None or minute is None or dashboard.is_pm is None:
            return None
        if hour_value < 0 or minute < 0 or minute >= 60:
            return None

        hour = hour_value % 24
        if dashboard.is_pm:
            if hour < 12:
                hour = (hour % 12) + 12
        elif hour == 12:
            hour = 0

        try:
            now = dt_util.now()
            return now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            return None


class ValveRegenerationTimeSensor(ValveDashboardSensor):
    """Report the valve's scheduled regeneration or backwash time of day.

    The EVB019 Dashboard carries only an hour (1-12) and a PM flag. Keep the
    fork's text form, such as "10:00 PM", so existing automations still match.
    """

    _attr_name = "Regeneration time"

    @classmethod
    def supports(cls, capabilities: ValveCapabilities) -> bool:
        """Require a confirmed EVB019; EVB034 Dashboards omit the field."""
        firmware = capabilities.firmware_version
        return firmware is not None and 0 < firmware < 600

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="regeneration_time",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> str | None:
        if dashboard is None:
            return None
        hour = dashboard.regeneration_time_hour
        if hour is None or not 0 <= hour < 24:
            return None
        if hour > 12:
            return f"{hour:02d}:00"
        period = "PM" if dashboard.regeneration_time_is_pm else "AM"
        return f"{12 if hour == 0 else hour}:00 {period}"


class ValveBatteryCapacitySensor(ValveDashboardSensor):
    """Represent the battery capacity reported by a non-Clack valve."""

    _attr_name = "Battery"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.BATTERY

    @classmethod
    def supports(cls, capabilities: ValveCapabilities) -> bool:
        """Require a confirmed non-Clack controller."""
        return capabilities.is_clack_valve is False

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="battery",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> int | None:
        if dashboard is None:
            return None
        return dashboard.battery_capacity


class ValveSoftWaterRemainingSensor(ValveDashboardSensor):
    """Represent the soft water remaining until regeneration for metered valves."""

    _attr_name = "Soft water remaining"
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.MEASUREMENT

    @classmethod
    def supports(cls, capabilities: ValveCapabilities) -> bool:
        """Require a confirmed metered softener or twin."""
        return capabilities.is_metered_softener is True

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="soft_water_remaining",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> int | None:
        if dashboard is None:
            return None
        return dashboard.water_remaining_until_regeneration


class ValveDaysUntilRegenerationSensor(ValveDashboardSensor):
    """Represent the countdown until the next scheduled regeneration."""

    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    @classmethod
    def supports(cls, capabilities: ValveCapabilities) -> bool:
        """Require a confirmed non-metered, non-twin program."""
        return capabilities.is_metered_softener is False

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="days_until_regeneration",
        )

    @property
    def name(self) -> str:
        """Name the countdown for the confirmed time-clock or backwash program."""
        if self._connection.entity_capabilities.valve_type == "TimeClockSoftener":
            return "Days until regeneration"
        return "Days until backwash"

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> int | None:
        if dashboard is None:
            return None
        return dashboard.air_recharge


class ValveWaterUsageTodaySensor(ValveDashboardSensor):
    """Represent the total water usage recorded for the current day."""

    _attr_name = "Water usage today"
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="water_usage_today",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> int | None:
        if dashboard is None:
            return None
        return dashboard.water_usage


class ValvePeakFlowTodaySensor(ValveDashboardSensor):
    """Represent the peak flow recorded for the current day."""

    _attr_name = "Peak flow today"
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.GALLONS_PER_MINUTE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection
    ) -> None:
        super().__init__(
            advertisement,
            connection,
            unique_id_suffix="peak_flow_today",
        )

    def _extract_native_value(
        self, dashboard: ValveDashboardData | None
    ) -> float | None:
        if dashboard is None:
            return None
        return dashboard.peak_flow


class ValveLastSuccessfulUpdateSensor(ValveConnectionEntity, SensorEntity):
    """Record when the valve last returned a validated Dashboard reading.

    It stays available while the valve is out of range, so troubleshooting
    shows how long readings have been missing.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, advertisement: ValveAdvertisement, connection: ValveConnection) -> None:
        """Keep the fork's unique ID so existing history continues."""
        super().__init__(
            advertisement, connection, "last_successful_update", "Last successful update"
        )

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> datetime | None:
        return self._connection.last_success

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._connection.add_dashboard_listener(self._publish))


class ValveLastClockSyncSensor(ValveConnectionEntity, SensorEntity):
    """Record when the integration last set an EVB019 valve's clock.

    The time is kept in memory, as in the fork: it is unknown after a restart
    until the next manual or automatic synchronization.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, advertisement: ValveAdvertisement, connection: ValveConnection,
        maintenance: ValveMaintenance,
    ) -> None:
        """Keep the fork's unique ID so existing history continues."""
        super().__init__(advertisement, connection, "last_clock_sync", "Last clock sync")
        self._maintenance = maintenance

    @property
    def supported(self) -> bool:
        return is_confirmed_evb019(self._connection)

    @property
    def available(self) -> bool:
        return self.supported

    @property
    def native_value(self) -> datetime | None:
        return self._maintenance.state(self._connection).last_clock_sync

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._maintenance.add_listener(self._connection, self._publish))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up dashboard-driven sensors for Chandler valves."""

    async_add_cycle_entities(
        hass, entry, async_add_entities,
        lambda adv, conn: [ValveCurrentCycleSensor(adv, conn), ValveCycleTimeSensor(adv, conn)],
    )
    async_add_connection_entities(
        hass, entry, async_add_entities,
        lambda adv, conn: [ValveLastSuccessfulUpdateSensor(adv, conn)],
    )
    maintenance: ValveMaintenance = hass.data[DOMAIN][entry.entry_id][DATA_MAINTENANCE]
    async_add_connection_entities(
        hass, entry, async_add_entities,
        lambda adv, conn: [ValveLastClockSyncSensor(adv, conn, maintenance)],
    )
    extended: ValveExtendedData = hass.data[DOMAIN][entry.entry_id][DATA_EXTENDED]
    async_add_connection_entities(
        hass, entry, async_add_entities,
        lambda adv, conn: [
            *(ValveRegenPositionSensor(adv, conn, extended, index) for index in range(8)),
            *(sensor_type(adv, conn, extended) for sensor_type in HISTORY_SENSOR_TYPES),
        ],
    )
    entry_data = hass.data[DOMAIN][entry.entry_id]
    discovery_manager: ValveDiscoveryManager = entry_data[DATA_DISCOVERY_MANAGER]
    connection_manager: ValveConnectionManager = entry_data[DATA_CONNECTION_MANAGER]

    sensor_types = (
        ValvePresentFlowSensor,
        ValveWaterHardnessSensor,
        ValveTimeOfDaySensor,
        ValveRegenerationTimeSensor,
        ValveBatteryCapacitySensor,
        ValveSoftWaterRemainingSensor,
        ValveDaysUntilRegenerationSensor,
        ValveWaterUsageTodaySensor,
        ValvePeakFlowTodaySensor,
    )
    valves: dict[str, dict[type[ValveDashboardSensor], ValveDashboardSensor]] = {}

    @callback
    def _handle_discovery(
        advertisement: ValveAdvertisement,
        change: ValveDiscoveryChange = ValveDiscoveryChange.AVAILABLE,
    ) -> None:
        address = advertisement.address
        if (sensors := valves.get(address)) is not None:
            for sensor in sensors.values():
                sensor.async_handle_bluetooth_update(advertisement, change)
            return
        if change is ValveDiscoveryChange.UNAVAILABLE:
            return

        connection = connection_manager.get_connection(address)
        if connection is None:
            _LOGGER.debug("Delaying Dashboard sensors for %s; connection not ready", address)
            return
        sensors = valves[address] = {}

        @callback
        def _register_supported() -> None:
            latest = connection.latest_advertisement
            if latest is None:
                return
            capabilities = connection.entity_capabilities
            new_entities: list[ValveDashboardSensor] = []
            for sensor_type in sensor_types:
                if sensor_type in sensors or not sensor_type.supports(capabilities):
                    continue
                entity = sensor_type(latest, connection)
                entity.async_set_via_device_id(entry_data[DATA_DISCOVERY_DEVICE_ID])
                sensors[sensor_type] = entity
                new_entities.append(entity)
            if new_entities:
                async_add_entities(new_entities)

        entry.async_on_unload(connection.add_capability_listener(_register_supported))
        _register_supported()

    for advertisement in discovery_manager.devices.values():
        _handle_discovery(advertisement)
    entry.async_on_unload(discovery_manager.async_add_listener(_handle_discovery))


_AERATION_VALVE_TYPES = frozenset({
    "NitroFilter", "Sidekick", "CommercialAeration", "CenturionNitroSidekick",
    "CenturionNitroSidekickV3", "NitroPro", "NitroProSidekick",
})
# CsAdvancedSettingsViewModel titles for the aeration family (the fork's
# CS_Aeration_Fltr): decompress and air release in seconds, others in minutes.
_AERATION_POSITIONS = (
    ("Decompress", UnitOfTime.SECONDS), ("Air release", UnitOfTime.SECONDS),
    ("Backwash", UnitOfTime.MINUTES), ("Rest", UnitOfTime.MINUTES),
    ("Air draw", UnitOfTime.MINUTES), ("Rapid rinse", UnitOfTime.MINUTES),
    ("Position 7", UnitOfTime.MINUTES), ("Position 8", UnitOfTime.MINUTES),
)
_SALT_DOSE_VALVE_TYPES = frozenset({"MeteredSoftener", "CommercialMeteredSoftener"})


class ValveExtendedSensor(ValveConnectionEntity, SensorEntity):
    """A diagnostic sensor fed by an optional EVB019 response.

    Disabled by default: enabling one is what makes the integration read the
    response (Advanced Settings hourly, Status and History every 6 hours).
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _reading: ExtendedReading

    def __init__(self, advertisement: ValveAdvertisement, connection: ValveConnection,
                 extended: ValveExtendedData, suffix: str, name: str) -> None:
        super().__init__(advertisement, connection, suffix, name)
        self._extended = extended

    @property
    def _state(self) -> ValveExtendedState:
        return self._extended.state(self._connection.address)

    @property
    def supported(self) -> bool:
        return is_confirmed_evb019(self._connection)

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._extended.add_listener(self._connection, self._reading, self._publish)
        )


class ValveRegenPositionSensor(ValveExtendedSensor):
    """One regeneration step's configured duration (Advanced Settings, read-only)."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _reading = ExtendedReading.ADVANCED_SETTINGS

    def __init__(self, advertisement: ValveAdvertisement, connection: ValveConnection,
                 extended: ValveExtendedData, index: int) -> None:
        """Keep the fork's unique IDs, regen_pos_1 to regen_pos_8."""
        self._index = index
        super().__init__(advertisement, connection, extended, f"regen_pos_{index + 1}",
                         f"Regen position {index + 1}")

    @property
    def _aeration(self) -> bool:
        capabilities = self._connection.entity_capabilities
        return capabilities.valve_type in _AERATION_VALVE_TYPES or capabilities.valve_type is None

    @property
    def _salt_dose(self) -> bool:
        capabilities = self._connection.entity_capabilities
        return self._index == 4 and (
            capabilities.valve_type in _SALT_DOSE_VALVE_TYPES or bool(capabilities.is_twin_valve)
        )

    @property
    def name(self) -> str:
        if self._aeration and not self._salt_dose:
            return f"{_AERATION_POSITIONS[self._index][0]} duration"
        return self._attr_name

    @property
    def native_unit_of_measurement(self) -> str:
        if self._salt_dose:
            return "lb"
        if self._aeration:
            return _AERATION_POSITIONS[self._index][1]
        return UnitOfTime.MINUTES

    @property
    def native_value(self) -> int | None:
        data = self._state.advanced
        if data is None or len(data.positions) <= self._index:
            return None
        return data.positions[self._index]

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        data, defaults = self._state.advanced, self._state.advanced_defaults
        attributes: dict[str, object] = {"position_index": self._index + 1}
        if defaults is not None and len(defaults.positions) > self._index:
            attributes["default_value"] = defaults.positions[self._index]
        if data is not None and len(data.position_not_adjustable) > self._index:
            attributes["not_adjustable"] = data.position_not_adjustable[self._index]
        return attributes


class ValveHistorySensor(ValveExtendedSensor):
    """A counter or graph from Status and History (119)."""

    _reading = ExtendedReading.HISTORY
    _field: str
    _graph: str | None = None
    _graph_count_name = "days"

    def __init__(self, advertisement: ValveAdvertisement, connection: ValveConnection,
                 extended: ValveExtendedData) -> None:
        super().__init__(advertisement, connection, extended, self._suffix, self._label)

    @property
    def native_value(self) -> float | int | None:
        data = self._state.history
        if data is None:
            return None
        value = getattr(data, self._field)
        if self._graph is not None:
            return float(value[-1]) if value else None
        return value

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        data = self._state.history
        if self._graph is None or data is None or not (values := getattr(data, self._graph)):
            return None
        return {self._graph: list(values), self._graph_count_name: len(values)}


class ValveHistoryTotalGallonsSensor(ValveHistorySensor):
    _suffix, _label, _field = "history_total_gallons", "History total gallons", "total_gallons"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING


class ValveHistoryTotalGallonsResettableSensor(ValveHistorySensor):
    _suffix, _label = "history_total_gallons_resettable", "History total gallons resettable"
    _field = "total_gallons_resettable"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.TOTAL


class ValveHistoryRegenCounterSensor(ValveHistorySensor):
    _suffix, _label, _field = "history_regen_counter", "History regen count", "regen_counter"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING


class ValveHistoryRegenCounterResettableSensor(ValveHistorySensor):
    _suffix, _label = "history_regen_counter_resettable", "History regen count resettable"
    _field = "regen_counter_resettable"
    _attr_state_class = SensorStateClass.TOTAL


class ValveHistoryWaterUsageDaySensor(ValveHistorySensor):
    """Latest day's usage; the 62-day graph is an attribute kept out of the recorder."""

    _suffix, _label = "history_water_usage_day", "History water usage day"
    _field = _graph = "water_usage_day"
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"water_usage_day", "days"})


class ValveHistoryWaterUsageRegenSensor(ValveHistorySensor):
    """Latest regeneration's usage; the 42-regeneration graph is unrecorded."""

    _suffix, _label = "history_water_usage_regen", "History water usage per regen"
    _field = _graph = "water_usage_regen"
    _graph_count_name = "count"
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"water_usage_regen", "count"})


class ValveHistoryPeakFlowSensor(ValveHistorySensor):
    """Latest day's peak flow; the 62-day graph is unrecorded."""

    _suffix, _label = "history_peak_flow", "History peak flow"
    _field = _graph = "peak_flow"
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.GALLONS_PER_MINUTE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"peak_flow", "days"})


HISTORY_SENSOR_TYPES = (
    ValveHistoryTotalGallonsSensor, ValveHistoryTotalGallonsResettableSensor,
    ValveHistoryRegenCounterSensor, ValveHistoryRegenCounterResettableSensor,
    ValveHistoryWaterUsageDaySensor, ValveHistoryWaterUsageRegenSensor,
    ValveHistoryPeakFlowSensor,
)
