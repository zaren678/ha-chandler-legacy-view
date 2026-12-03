"""Valve error decoding and the problem binary sensor.

Water System 6.18.2 converts EVB019 one-hot advertisement bits to
CsValveError values and shows unrecognized nonzero patterns as No Error.
The sensor keeps the raw byte so those patterns still report a problem.
"""

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.chandler_legacy_view.const import DOMAIN
from custom_components.chandler_legacy_view.discovery import _classify_manufacturer_data
from custom_components.chandler_legacy_view.entity import (
    _valve_error_display,
    valve_error_active,
)
from packets import EVB034_622, MODERN_422


def classify(payload: bytes):
    return _classify_manufacturer_data({1850: payload[2:]}, None)


def with_error(payload: bytes, raw: int) -> bytes:
    data = bytearray(payload)
    data[3] = raw
    return bytes(data)


@pytest.mark.parametrize(("raw", "code"), [
    (0, 0), (1, 2), (2, 3), (4, 4), (8, 5), (16, 6), (32, 7),
])
def test_evb019_one_hot_bits_decode_to_app_codes(raw, code):
    result = classify(with_error(MODERN_422, raw))
    assert (result.valve_error, result.valve_error_raw) == (code, raw)


def test_evb034_reports_the_error_code_directly():
    result = classify(with_error(EVB034_622, 193))
    assert (result.valve_error, result.valve_error_raw) == (193, 193)


def test_unknown_nonzero_evb019_bits_remain_a_problem():
    result = classify(with_error(MODERN_422, 3))
    assert result.valve_error == 0
    assert valve_error_active(result.valve_error, result.valve_error_raw) is True
    assert _valve_error_display(0, False, 3) == "Unknown valve error (raw code 3)"


def test_error_activity_and_display_text():
    assert valve_error_active(0, 0) is False
    assert valve_error_active(None, None) is None
    assert valve_error_active(42, None) is True
    assert _valve_error_display(0, False, 0) == "No Error"
    assert _valve_error_display(7, True, 32) == "Drive 1 motor timeout error"
    assert _valve_error_display(7, False, 32) == "TWEDO motor timeout error"
    assert _valve_error_display(193, False, 193) == (
        "Power debounced, if this happens frequently, check power supply"
    )
    assert _valve_error_display(42, False) == "Unknown valve error (code 42)"


async def test_problem_sensor_follows_advertisements(hass, runtime_factory, bluetooth_io):
    await runtime_factory()
    bluetooth_io.advertise(payload=with_error(MODERN_422, 0))
    await hass.async_block_till_done()
    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, "valve-a_valve_error"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state.state == "off"
    assert state.attributes["device_class"] == "problem"
    assert state.attributes["valve_error"] == "No Error"

    bluetooth_io.advertise(payload=with_error(MODERN_422, 4))
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "on"
    assert state.attributes["valve_error"] == "Lost home, can't find it after looking"
    assert (state.attributes["valve_error_code"], state.attributes["valve_error_raw"]) == (4, 4)

    bluetooth_io.advertise(payload=with_error(MODERN_422, 3))
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "on"
    assert state.attributes["valve_error"] == "Unknown valve error (raw code 3)"

    bluetooth_io.expire()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unavailable"
