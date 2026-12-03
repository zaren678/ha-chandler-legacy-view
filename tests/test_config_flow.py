"""Adding the integration from the UI or from a Bluetooth discovery offer."""

import json
from pathlib import Path

import pytest
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from custom_components.chandler_legacy_view.const import DOMAIN, VALVE_MATCHERS

MANIFEST = Path(__file__).parents[1] / "custom_components" / DOMAIN / "manifest.json"


@pytest.fixture
async def flows(hass, bluetooth_io, transport):
    # The manifest depends on bluetooth. Mark it set up so the real flow and
    # entry setup do not start HA's adapter, USB, or D-Bus host services;
    # bluetooth_io and transport supply the scanner and GATT boundaries.
    hass.config.components.add("bluetooth")
    yield hass.config_entries.flow
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


async def test_user_setup_creates_one_entry_with_the_default_passcode(hass, flows):
    result = await flows.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Chandler Legacy View"
    entry = result["result"]
    assert entry.data == {"default_passcode": "1234"}
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # One entry already monitors every valve in range; a second would race it
    # for the same Bluetooth connections.
    again = await flows.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT
    assert again["reason"] == "single_instance_allowed"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


async def test_discovered_valve_is_offered_by_name_and_confirmed(hass, flows, bluetooth_io):
    info = bluetooth_io.service_info(name="CS_Meter_Soft")
    result = await flows.async_init(DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": "Metered Softener"}
    [offer] = flows.async_progress_by_handler(DOMAIN)
    assert offer["context"]["title_placeholders"] == {"name": "Metered Softener"}
    assert hass.config_entries.async_entries(DOMAIN) == []

    result = await flows.async_configure(result["flow_id"], user_input={})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {"default_passcode": "1234"}
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


async def test_second_valve_does_not_open_a_second_offer(hass, flows, bluetooth_io):
    first = await flows.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH},
        data=bluetooth_io.service_info("valve-a", name="CS_Meter_Soft"),
    )
    second = await flows.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH},
        data=bluetooth_io.service_info("valve-b", name="C2_1A"),
    )
    assert first["type"] is FlowResultType.FORM
    assert second["type"] is FlowResultType.ABORT
    assert second["reason"] == "already_in_progress"
    assert len(flows.async_progress_by_handler(DOMAIN)) == 1


async def test_discovery_is_not_offered_once_set_up(hass, flows, bluetooth_io):
    await flows.async_init(DOMAIN, context={"source": SOURCE_USER})
    await hass.async_block_till_done()
    result = await flows.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=bluetooth_io.service_info(),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"
    assert flows.async_progress_by_handler(DOMAIN) == []


async def test_manual_setup_dismisses_a_pending_discovery_offer(hass, flows, bluetooth_io):
    # Home Assistant does this for single-entry integrations; the test guards
    # the manifest flag. A lingering Discovered card could only fail.
    await flows.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=bluetooth_io.service_info(),
    )
    result = await flows.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert flows.async_progress_by_handler(DOMAIN) == []


async def test_manual_setup_replaces_an_ignored_discovery(hass, flows, bluetooth_io):
    await flows.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=bluetooth_io.service_info(),
    )
    [offer] = flows.async_progress_by_handler(DOMAIN)
    # The Ignore button starts this flow with the offer's unique ID.
    ignored = await flows.async_init(
        DOMAIN, context={"source": "ignore"},
        data={"unique_id": offer["context"]["unique_id"], "title": "Metered Softener"},
    )
    assert ignored["type"] is FlowResultType.CREATE_ENTRY
    assert flows.async_progress_by_handler(DOMAIN) == []
    result = await flows.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.source == SOURCE_USER
    assert entry.state is ConfigEntryState.LOADED


def test_manifest_discovery_matches_the_names_the_integration_tracks():
    # Home Assistant uses the manifest to offer setup, while the running
    # integration subscribes with VALVE_MATCHERS. If they diverge, users are
    # offered setup for devices that never appear, or never offered it for
    # supported valves.
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["bluetooth"] == list(VALVE_MATCHERS)


@pytest.mark.parametrize(("user_input", "field", "error"), [
    ({"default_passcode": "12a4"}, "default_passcode", "invalid_passcode"),
    ({"device_passcode": "4321"}, "base", "device_required"),
    ({"device_address": "valve-a", "device_passcode": "123"}, "device_passcode", "invalid_passcode"),
    ({"device_address": "valve-a", "device_passcode": "4321", "remove_override": True},
     "device_passcode", "passcode_not_expected"),
    ({"device_address": "valve-a"}, "device_passcode", "passcode_required"),
    ({"device_address": "valve-a", "device_on_demand_interval": 5,
      "inherit_on_demand_interval": True}, "device_on_demand_interval", "interval_not_expected"),
])
async def test_invalid_options_explain_the_problem_and_save_nothing(
    hass, runtime_factory, bluetooth_io, user_input, field, error,
):
    entry = await runtime_factory()
    bluetooth_io.advertise()
    await hass.async_block_till_done()
    original = dict(entry.options), dict(entry.data)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(flow["flow_id"], user_input=user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {field: error}
    assert (dict(entry.options), dict(entry.data)) == original
