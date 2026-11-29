"""Entities: what they show, and what they write to the unit."""

import json
from pathlib import Path

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError

from custom_components.salda_smarty import sensor, select

from conftest import call

ROOT = Path(__file__).resolve().parents[1]


async def test_shows_decoded_values(hass, setup_integration, entity_id):
    def state(platform, key):
        return hass.states.get(entity_id(platform, key))

    assert state("sensor", "supply_temperature").state == "18.3"
    assert state("sensor", "outdoor_temperature").state == "16.0"
    assert state("sensor", "supply_airflow").state == "266"
    assert state("sensor", "filter_days_left").state == "89"
    assert state("sensor", "required_supply_temperature").state == "22.5"
    assert state("sensor", "unit_state").state == "economy"
    assert state("sensor", "active_alarms").state == "0"
    assert state("number", "speed_1_setpoint").state == "22.5"
    assert state("number", "speed_2_setpoint").state == "unknown"  # energy saving
    assert state("number", "speed_3_setpoint").state == "21.0"
    assert state("number", "boost_duration").state == "15.0"
    assert state("select", "season_mode").state == "summer"
    assert state("binary_sensor", "alarm").state == STATE_OFF
    assert state("switch", "boost").state == STATE_OFF
    assert state("switch", "night_cooling").state == STATE_OFF
    fan = hass.states.get("fan.salda_smarty")
    assert fan.state == STATE_ON
    assert fan.attributes["percentage"] == 66
    assert fan.attributes["preset_mode"] is None


async def test_sensors_that_are_not_fitted_are_left_out(hass, setup_integration, entity_id):
    assert entity_id("sensor", "exhaust_temperature") is None
    assert entity_id("sensor", "extract_humidity") is None
    assert entity_id("sensor", "supply_filter_pressure") is None
    assert entity_id("switch", "humidity_boost") is None
    assert entity_id("switch", "dryness_protection") is None


async def test_fitted_sensors_are_added(hass, fake_unit, config_entry, entity_id):
    fake_unit.ir.update({20: 52, 24: 455, 25: 640, 112: 40})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id("sensor", "exhaust_temperature")).state == "5.2"
    assert hass.states.get(entity_id("sensor", "extract_humidity")).state == "45.5"
    assert hass.states.get(entity_id("sensor", "extract_co2")).state == "640.0"
    assert hass.states.get(entity_id("sensor", "supply_filter_pressure")).state == "40"
    assert entity_id("switch", "humidity_boost") is not None


async def test_fan_speed_off_and_back_on(hass, setup_integration, fake_unit):
    await call(hass, "fan", "set_percentage", "fan.salda_smarty", percentage=100)
    await call(hass, "fan", "set_percentage", "fan.salda_smarty", percentage=20)
    await call(hass, "fan", "turn_off", "fan.salda_smarty")
    await call(hass, "fan", "turn_on", "fan.salda_smarty", percentage=100)
    assert fake_unit.writes == [("hr", 1, 3), ("hr", 1, 1), ("hr", 1, 0), ("hr", 1, 3)]


async def test_turning_on_starts_at_speed_1(hass, setup_integration, fake_unit):
    # Whatever speed it ran at before (the fake unit starts at speed 2).
    await call(hass, "fan", "turn_off", "fan.salda_smarty")
    await setup_integration.runtime_data.async_refresh()
    await call(hass, "fan", "turn_on", "fan.salda_smarty")
    assert fake_unit.writes == [("hr", 1, 0), ("hr", 1, 1)]


async def test_boost_preset_starts_the_fan_first_if_off(hass, setup_integration, fake_unit):
    await call(hass, "fan", "turn_off", "fan.salda_smarty")
    await setup_integration.runtime_data.async_refresh()
    fake_unit.writes.clear()
    await call(hass, "fan", "turn_on", "fan.salda_smarty", preset_mode="boost")
    assert fake_unit.writes == [("hr", 1, 1), ("coil", 5, 1)]


async def test_boost_switch(hass, setup_integration, fake_unit, entity_id):
    boost = entity_id("switch", "boost")
    await call(hass, "switch", "turn_on", boost)
    await setup_integration.runtime_data.async_refresh()
    assert hass.states.get(boost).state == STATE_ON
    assert hass.states.get(entity_id("binary_sensor", "boost_state")).state == STATE_ON
    assert hass.states.get("fan.salda_smarty").attributes["preset_mode"] == "boost"
    await call(hass, "switch", "turn_off", boost)
    assert fake_unit.writes == [("coil", 5, 1), ("coil", 5, 0)]


async def test_night_cooling_switch(hass, setup_integration, fake_unit, entity_id):
    await call(hass, "switch", "turn_on", entity_id("switch", "night_cooling"))
    assert fake_unit.writes == [("coil", 4, 1)]


async def test_numbers_write_setpoint_and_boost_duration(hass, setup_integration, fake_unit, entity_id):
    await call(hass, "number", "set_value", entity_id("number", "speed_3_setpoint"), value=21.5)
    await call(hass, "number", "set_value", entity_id("number", "speed_2_setpoint"), value=19)
    await call(hass, "number", "set_value", entity_id("number", "boost_duration"), value=30)
    assert fake_unit.writes == [("hr", 2, 215), ("hr", 4, 190), ("hr", 14, 1800)]


async def test_season_select(hass, setup_integration, fake_unit, entity_id):
    await call(hass, "select", "select_option", entity_id("select", "season_mode"),
               option="by_outdoor_temperature")
    assert fake_unit.writes == [("hr", 15, 3)]


async def test_buttons(hass, setup_integration, fake_unit, entity_id, freezer):
    await hass.config.async_set_time_zone("Europe/Vilnius")
    freezer.move_to("2026-11-02 12:05:09+00:00")  # 14:05:09 in Vilnius
    await call(hass, "button", "press", entity_id("button", "reset_filters"))
    await call(hass, "button", "press", entity_id("button", "reset_alarms"))
    await call(hass, "button", "press", entity_id("button", "sync_clock"))
    assert fake_unit.writes == [
        ("coil", 1, 1), ("hr", 202, 1),
        ("hr", 100, 26), ("hr", 101, 11), ("hr", 102, 2),
        ("hr", 104, 14), ("hr", 105, 5), ("hr", 106, 9), ("coil", 2, 1),
    ]


async def test_alarms_and_warnings(hass, setup_integration, fake_unit, entity_id):
    fake_unit.di.update({8: 1, 38: 1})
    await setup_integration.runtime_data.async_refresh()
    warning = hass.states.get(entity_id("binary_sensor", "warning"))
    alarm = hass.states.get(entity_id("binary_sensor", "alarm"))
    assert warning.state == STATE_ON
    assert warning.attributes["active"] == ["W.08 Warning! Too low supply temperature"]
    assert alarm.state == STATE_ON
    assert alarm.attributes["active"] == ["A.38 Alarm! Supply fan failure"]
    assert hass.states.get(entity_id("sensor", "active_alarms")).state == "2"


async def test_required_supply_is_unknown_in_standby(hass, setup_integration, fake_unit, entity_id):
    fake_unit.hr[1] = 0
    await setup_integration.runtime_data.async_refresh()
    assert hass.states.get(entity_id("sensor", "required_supply_temperature")).state == "unknown"
    assert hass.states.get("fan.salda_smarty").state == STATE_OFF


async def test_missed_polls_keep_values_until_the_third(hass, setup_integration, fake_unit, entity_id):
    coordinator = setup_integration.runtime_data
    supply = entity_id("sensor", "supply_temperature")
    fake_unit.offline = True
    for _ in range(2):
        await coordinator.async_refresh()
        assert hass.states.get(supply).state == "18.3"
    await coordinator.async_refresh()
    assert hass.states.get(supply).state == STATE_UNAVAILABLE
    fake_unit.offline = False
    await coordinator.async_refresh()
    assert hass.states.get(supply).state == "18.3"


async def test_failed_write_raises(hass, setup_integration, fake_unit):
    fake_unit.offline = True
    with pytest.raises(HomeAssistantError, match="Could not write"):
        await call(hass, "fan", "turn_off", "fan.salda_smarty")


async def test_setup_retries_when_unit_is_offline(hass, fake_unit, config_entry):
    fake_unit.offline = True
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert fake_unit.closed


async def test_unload_closes_connection(hass, setup_integration, fake_unit):
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    assert fake_unit.closed


async def test_pre_heater_runs_only_with_output_and_power_line(hass, setup_integration, fake_unit, entity_id):
    pre_heater = entity_id("binary_sensor", "pre_heater")
    assert hass.states.get(pre_heater).state == STATE_OFF
    fake_unit.ir[91] = 1000
    fake_unit.di[303] = 1
    await setup_integration.runtime_data.async_refresh()
    assert hass.states.get(pre_heater).state == STATE_ON
    fake_unit.di[303] = 0  # control output on but power line off: the element does not heat
    await setup_integration.runtime_data.async_refresh()
    assert hass.states.get(pre_heater).state == STATE_OFF


async def test_one_poll_is_six_requests(hass, setup_integration, fake_unit):
    fake_unit.reads = 0
    await setup_integration.runtime_data.async_refresh()
    assert fake_unit.reads == 6


async def test_entity_ids_match_the_builtin_integration(hass, setup_integration):
    """With the device named like the old one, automations keep their entity ids."""
    for eid in (
        "fan.salda_smarty",
        "switch.salda_smarty_boost",
        "button.salda_smarty_reset_filters_timer",
        "binary_sensor.salda_smarty_alarm",
        "binary_sensor.salda_smarty_warning",
        "binary_sensor.salda_smarty_boost_state",
        "sensor.salda_smarty_supply_air_temperature",
        "sensor.salda_smarty_extract_air_temperature",
        "sensor.salda_smarty_outdoor_air_temperature",
        "sensor.salda_smarty_supply_fan_speed",
        "sensor.salda_smarty_extract_fan_speed",
        "sensor.salda_smarty_filter_days_left",
    ):
        assert hass.states.get(eid) is not None, eid


def test_every_option_has_a_translation():
    strings = json.loads((ROOT / "custom_components/salda_smarty/translations/en.json").read_text())
    entity = strings["entity"]
    assert set(sensor.STATE_OPTIONS.values()) == set(entity["sensor"]["unit_state"]["state"])
    assert set(sensor.ACCESS_OPTIONS.values()) == set(entity["sensor"]["access_level"]["state"])
    assert set(select.SEASON_OPTIONS.values()) == set(entity["select"]["season_mode"]["state"])
    assert set(select.BYPASS_OPTIONS) == set(entity["select"]["bypass_mode"]["state"])
    keys = {d.translation_key for d in sensor.SENSORS}
    assert keys <= set(entity["sensor"])


@pytest.mark.parametrize("name", ["modbus.py", "unit.py"])
def test_shared_code_matches_the_panel(name):
    """The integration ships its own copy of the panel's salda package; keep them equal."""
    copy = ROOT / "custom_components/salda_smarty/salda" / name
    assert copy.read_bytes() == (ROOT / "salda" / name).read_bytes(), (
        f"cp salda/{name} custom_components/salda_smarty/salda/"
    )


@pytest.mark.parametrize(("name", "size"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_brand_icon_is_shipped(name, size):
    """HA (2026.x) shows a custom integration's icon from its brand/ folder (brands component)."""
    from PIL import Image

    with Image.open(ROOT / "custom_components/salda_smarty/brand" / name) as image:
        assert image.format == "PNG"
        assert image.size == (size, size)
        assert image.mode == "RGBA"  # transparent corners, for light and dark themes
        assert image.getpixel((0, 0))[3] == 0
