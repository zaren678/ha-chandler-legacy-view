"""Attributes kept out of Home Assistant's history database.

The recorder stores each distinct attribute set it sees. Attributes that
change every minute, or 62-entry graphs, would grow the database with
little history value. These tests ask the real recorder schema code what it
would store for the published state.
"""

import json

from homeassistant.components.recorder.db_schema import StateAttributes
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import CoreState, Event
from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import DOMAIN
from custom_components.chandler_legacy_view.extended import ExtendedReading
from test_extended_readings import history_packets, setup_with_enabled


def recorded_attributes(state):
    """Return the attributes the recorder would store for this state."""
    event = Event(EVENT_STATE_CHANGED, {
        "entity_id": state.entity_id, "old_state": None, "new_state": state,
    })
    return json.loads(StateAttributes.shared_attrs_bytes_from_event(event, None))


async def test_presence_keeps_volatile_advertisement_details_out_of_history(
    hass, runtime_factory, bluetooth_io,
):
    await runtime_factory()
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    entity_id = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, "valve-a")
    state = hass.states.get(entity_id)
    volatile = {"rssi", "connection_counter", "valve_time_hours", "valve_time_minutes"}

    # Still visible on the live state for templates and the UI.
    assert volatile <= state.attributes.keys()
    recorded = recorded_attributes(state)
    assert not volatile & recorded.keys()
    # Identity and status details remain in history.
    assert recorded["advertised_name"] == "CS_Meter_Soft"
    assert recorded["firmware_version"] == state.attributes["firmware_version"]


async def test_history_graphs_stay_out_of_history(
    hass, runtime_factory, entry_factory, bluetooth_io, transport, clock,
):
    suffixes = {
        "history_water_usage_day": ("water_usage_day", "days"),
        "history_water_usage_regen": ("water_usage_regen", "count"),
        "history_peak_flow": ("peak_flow", "days"),
    }
    valve, connection, extended = await setup_with_enabled(
        hass, runtime_factory, entry_factory, bluetooth_io, transport, tuple(suffixes),
    )
    valve.history.append(history_packets())
    hass.set_state(CoreState.running)
    await clock.run(extended.async_read(connection, ExtendedReading.HISTORY))
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    for suffix, graph in suffixes.items():
        state = hass.states.get(registry.async_get_entity_id("sensor", DOMAIN, f"valve-a_{suffix}"))
        assert set(graph) <= state.attributes.keys(), suffix
        recorded = recorded_attributes(state)
        assert not set(graph) & recorded.keys(), suffix
        # The summary state and its unit are still recorded.
        assert recorded["unit_of_measurement"] == state.attributes["unit_of_measurement"], suffix
