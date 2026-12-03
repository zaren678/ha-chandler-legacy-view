"""The Refresh now button requests a validated Dashboard read through HA."""

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import DATA_CONNECTION_MANAGER, DOMAIN
from packets import dashboard_frames


def entity_id(hass, platform, suffix):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"valve-a_{suffix}")


async def press(hass):
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id(hass, "button", "refresh_now")},
        blocking=True,
    )


async def test_refresh_now_reads_the_dashboard(hass, runtime_factory, bluetooth_io, transport, clock):
    entry = await runtime_factory()
    valve = transport.valve()
    valve.firmware_version = 422
    bluetooth_io.advertise()
    await hass.async_block_till_done()

    button = entity_id(hass, "button", "refresh_now")
    assert button is not None
    assert hass.states.get(button).name.endswith("Refresh now")
    assert hass.states.get(button).state != "unavailable"

    requests = valve.dashboard_requests
    valve.dashboards.append(dashboard_frames(gallons=321))
    await clock.run(press(hass))
    assert valve.dashboard_requests == requests + 1
    assert hass.states.get(entity_id(hass, "sensor", "water_usage_today")).state == "321"
    connection = hass.data[DOMAIN][entry.entry_id][DATA_CONNECTION_MANAGER].get_connection("valve-a")
    assert connection.last_success is not None


async def test_refresh_now_follows_bluetooth_presence(hass, runtime_factory, bluetooth_io, transport):
    entry = await runtime_factory()
    transport.valve().firmware_version = 422
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    button = entity_id(hass, "button", "refresh_now")

    bluetooth_io.expire()
    await hass.async_block_till_done()
    assert hass.states.get(button).state == "unavailable"
    connection = hass.data[DOMAIN][entry.entry_id][DATA_CONNECTION_MANAGER].get_connection("valve-a")
    with pytest.raises(HomeAssistantError):
        await connection.async_refresh()

    bluetooth_io.advertise()
    await hass.async_block_till_done()
    assert hass.states.get(button).state != "unavailable"
