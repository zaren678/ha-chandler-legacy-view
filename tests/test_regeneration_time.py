"""The EVB019 Dashboard's scheduled regeneration time, as the app shows it."""

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import DATA_CONNECTION_MANAGER, DOMAIN
from packets import EVB034_622, dashboard_frames


def regeneration_dashboard(hour: int, is_pm: bool, *, gallons=567):
    frames = dashboard_frames(gallons=gallons)
    first = bytearray(frames[0])
    first[16:18] = bytes((hour, int(is_pm)))
    frames[0] = bytes(first)
    return frames


def sensor_id(hass):
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "valve-a_regeneration_time")


@pytest.mark.parametrize(("hour", "is_pm", "expected"), [
    (10, True, "10:00 PM"), (2, False, "2:00 AM"), (12, False, "12:00 AM"), (0, True, "12:00 PM"),
])
async def test_evb019_reports_regeneration_time(
    hass, runtime_factory, bluetooth_io, transport, clock, hour, is_pm, expected,
):
    entry = await runtime_factory()
    transport.valve().firmware_version = 422
    transport.valve().dashboards.append(regeneration_dashboard(hour, is_pm))
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    connection = hass.data[DOMAIN][entry.entry_id][DATA_CONNECTION_MANAGER].get_connection("valve-a")
    await clock.run(connection.async_refresh())
    await hass.async_block_till_done()

    state = hass.states.get(sensor_id(hass))
    assert state.name.endswith("Regeneration time")
    assert state.state == expected


async def test_evb034_does_not_offer_regeneration_time(hass, runtime_factory, bluetooth_io):
    await runtime_factory()
    bluetooth_io.advertise(payload=EVB034_622)
    await hass.async_block_till_done()
    assert sensor_id(hass) is None
