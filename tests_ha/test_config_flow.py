"""Adding, reconfiguring and tuning the integration."""

import probatio
import pytest

from homeassistant.config_entries import SOURCE_USER
from homeassistant.helpers import config_validation as cv
from homeassistant.const import CONF_HOST, CONF_PIN, CONF_SCAN_INTERVAL
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError

from custom_components.salda_smarty.const import CONF_UNIT_ID, DOMAIN

from conftest import GATEWAY, PIN, call


async def _configure(hass, entry, user_input):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done()
    return result


def _suggested(result, key):
    for field in result["data_schema"].schema:
        if field == key:
            return (field.description or {}).get("suggested_value")
    raise KeyError(key)


async def test_user_flow_creates_entry(hass, fake_unit):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], dict(GATEWAY))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Salda Smarty"
    assert result["data"] == GATEWAY


def _field(result, name):
    # What the frontend receives (homeassistant/helpers/data_entry_flow.py serializes it this way).
    serialized = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
    return next(f for f in serialized if f["name"] == name)


async def test_unit_id_is_a_number_box_not_a_slider(hass, fake_unit, config_entry):
    # The frontend draws a slider for a plain int with a small min-max range (0-247).
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert _field(result, CONF_UNIT_ID)["selector"]["number"]["mode"] == "box"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**GATEWAY, CONF_UNIT_ID: 3}
    )
    assert type(result["data"][CONF_UNIT_ID]) is int  # the Modbus client packs it as a byte
    assert result["data"][CONF_UNIT_ID] == 3


async def test_reconfigure_unit_id_is_a_number_box(hass, setup_integration):
    result = await setup_integration.start_reconfigure_flow(hass)
    assert _field(result, CONF_UNIT_ID)["selector"]["number"]["mode"] == "box"


async def test_user_flow_reports_unreachable_gateway_and_recovers(hass, fake_unit):
    fake_unit.offline = True
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], dict(GATEWAY))
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    fake_unit.offline = False
    result = await hass.config_entries.flow.async_configure(result["flow_id"], dict(GATEWAY))
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_same_gateway_twice_is_refused(hass, setup_integration):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], dict(GATEWAY))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_changes_gateway_address(hass, setup_integration):
    entry = setup_integration
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**GATEWAY, CONF_HOST: "192.0.2.99"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "192.0.2.99"


async def test_options_set_polling_interval(hass, setup_integration):
    entry = setup_integration
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 30}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {CONF_SCAN_INTERVAL: 30}
    assert entry.runtime_data.update_interval.total_seconds() == 30


async def test_saved_pin_unlocks_the_unit_without_the_unlock_action(hass, setup_integration, fake_unit):
    entry = setup_integration
    result = await _configure(hass, entry, {CONF_SCAN_INTERVAL: 15, CONF_PIN: str(PIN)})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    fake_unit.ir[106] = 0  # locked
    await entry.runtime_data.async_refresh()
    await call(hass, "number", "set_value", "number.salda_smarty_supply_fan_power_speed_1", value=30)
    assert fake_unit.writes == [("hr", 198, PIN), ("hr", 450, 300)]


async def test_saved_pin_survives_a_restart(hass, setup_integration, fake_unit):
    entry = setup_integration
    await _configure(hass, entry, {CONF_SCAN_INTERVAL: 15, CONF_PIN: str(PIN)})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    fake_unit.ir[106] = 0
    await entry.runtime_data.async_refresh()
    await call(hass, "number", "set_value", "number.salda_smarty_supply_fan_power_speed_1", value=30)
    assert fake_unit.writes == [("hr", 198, PIN), ("hr", 450, 300)]


async def test_options_form_keeps_the_saved_pin_filled_in(hass, setup_integration):
    entry = setup_integration
    await _configure(hass, entry, {CONF_SCAN_INTERVAL: 15, CONF_PIN: str(PIN)})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert _suggested(result, CONF_PIN) == str(PIN)  # saving the form unchanged keeps it


async def test_empty_pin_removes_it(hass, setup_integration, fake_unit):
    entry = setup_integration
    await _configure(hass, entry, {CONF_SCAN_INTERVAL: 15, CONF_PIN: str(PIN)})
    await _configure(hass, entry, {CONF_SCAN_INTERVAL: 15, CONF_PIN: ""})
    assert CONF_PIN not in entry.options
    fake_unit.ir[106] = 0
    await entry.runtime_data.async_refresh()
    with pytest.raises(ServiceValidationError, match="locked"):
        await call(hass, "number", "set_value", "number.salda_smarty_supply_fan_power_speed_1", value=30)


@pytest.mark.parametrize("pin", ["12a4", "10000", "-1", "1.5"])
async def test_pin_must_be_a_whole_number_up_to_9999(hass, setup_integration, pin):
    result = await _configure(hass, setup_integration, {CONF_SCAN_INTERVAL: 15, CONF_PIN: pin})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PIN: "invalid_pin"}
    assert CONF_PIN not in setup_integration.options
