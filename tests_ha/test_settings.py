"""Settings, the weekly schedule, holidays, the alarm log and the adjuster PIN."""

import json
from pathlib import Path

import pytest
import yaml

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.salda_smarty.const import DOMAIN
from custom_components.salda_smarty.salda.modbus import ModbusError

from conftest import PIN, call

ROOT = Path(__file__).resolve().parents[1]


async def action(hass, service, **data):
    return await hass.services.async_call(DOMAIN, service, data, blocking=True)


def state(hass, entity_id, platform, key):
    return hass.states.get(entity_id(platform, key))


async def test_shows_settings(hass, setup_integration, entity_id):
    assert state(hass, entity_id, "number", "winter_start_month").state == "11"
    assert state(hass, entity_id, "number", "season_temperature_limit").state == "5"
    assert state(hass, entity_id, "number", "night_cooling_extract_start").state == "19.0"
    assert state(hass, entity_id, "number", "night_cooling_supply_setpoint").state == "15.0"
    assert state(hass, entity_id, "number", "supply_fan_power_speed_1").state == "25.0"
    assert state(hass, entity_id, "number", "extract_fan_power_boost").state == "100.0"
    assert state(hass, entity_id, "time", "night_cooling_start").state == "20:00:00"
    assert state(hass, entity_id, "time", "night_cooling_stop").state == "08:00:00"
    assert state(hass, entity_id, "sensor", "supply_airflow_speed_1").state == "112"
    assert state(hass, entity_id, "sensor", "extract_airflow_boost").state == "450"


async def test_rarely_used_settings_start_disabled(hass, setup_integration, entity_id):
    registry = er.async_get(hass)
    for key in ("supply_temperature_correction", "outdoor_temperature_correction"):
        assert registry.async_get(entity_id("number", key)).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    # Corrections for sensors that are not fitted, and humidity settings without an RH sensor.
    assert entity_id("number", "exhaust_temperature_correction") is None
    assert entity_id("number", "humidity_winter_setpoint") is None


async def test_setting_numbers_write_the_unit(hass, setup_integration, fake_unit, entity_id):
    await call(hass, "number", "set_value", entity_id("number", "season_temperature_limit"), value=8)
    await call(hass, "number", "set_value", entity_id("number", "night_cooling_extract_start"), value=18.5)
    await call(hass, "number", "set_value", entity_id("number", "winter_start_month"), value=10)
    await call(hass, "number", "set_value", entity_id("number", "supply_fan_power_speed_2"), value=55)
    assert fake_unit.writes == [("hr", 20, 8), ("hr", 29, 185), ("hr", 16, 10), ("hr", 451, 550)]


async def test_fan_power_must_not_decrease_with_speed(hass, setup_integration, fake_unit, entity_id):
    with pytest.raises(ServiceValidationError, match="must not decrease"):
        await call(hass, "number", "set_value", entity_id("number", "supply_fan_power_speed_1"), value=60)
    assert fake_unit.writes == []


async def test_night_cooling_times(hass, setup_integration, fake_unit, entity_id):
    await call(hass, "time", "set_value", entity_id("time", "night_cooling_start"), time="22:30:00")
    assert fake_unit.writes == [("hr", 25, 22), ("hr", 26, 30)]


async def test_energy_saving_switches(hass, setup_integration, fake_unit, entity_id):
    coordinator = setup_integration.runtime_data
    speed_1 = entity_id("switch", "speed_1_energy_saving")
    speed_2 = entity_id("switch", "speed_2_energy_saving")
    assert hass.states.get(speed_1).state == STATE_OFF
    assert hass.states.get(speed_2).state == STATE_ON
    assert entity_id("switch", "speed_3_energy_saving") is None  # Comfort always has a setpoint

    await call(hass, "switch", "turn_on", speed_1)
    await coordinator.async_refresh()
    assert hass.states.get(speed_1).state == STATE_ON
    # Leaving energy saving restores the setpoint the speed had, or else Comfort's.
    await call(hass, "switch", "turn_off", speed_1)
    await call(hass, "switch", "turn_off", speed_2)
    assert fake_unit.writes == [("hr", 6, 0), ("hr", 6, 225), ("hr", 4, 210)]


async def test_settings_are_reread_every_five_minutes(hass, setup_integration, fake_unit):
    coordinator = setup_integration.runtime_data
    fake_unit.reads = 0
    for _ in range(19):  # 15 s polling
        await coordinator.async_refresh()
    assert fake_unit.reads == 19 * 6
    await coordinator.async_refresh()
    assert fake_unit.reads == 19 * 6 + (6 + 5)


async def test_bypass_starts_in_auto_showing_the_live_position(hass, setup_integration, entity_id):
    assert state(hass, entity_id, "select", "bypass_mode").state == "auto"
    assert state(hass, entity_id, "number", "bypass_position").state == "25.0"
    registry = er.async_get(hass)
    for platform, key in (("select", "bypass_mode"), ("number", "bypass_position")):
        assert registry.async_get(entity_id(platform, key)).entity_category is None  # everyday controls


async def test_bypass_slider_holds_the_position_in_manual(hass, setup_integration, fake_unit, entity_id):
    await call(hass, "number", "set_value", entity_id("number", "bypass_position"), value=100)
    assert fake_unit.writes == [("hr", 415, 1000)]
    fake_unit.ir[93] = 600  # the damper is still on its way
    await setup_integration.runtime_data.async_refresh()
    assert state(hass, entity_id, "select", "bypass_mode").state == "manual"
    assert state(hass, entity_id, "number", "bypass_position").state == "100.0"


async def test_bypass_manual_keeps_the_current_position(hass, setup_integration, fake_unit, entity_id):
    fake_unit.ir[93] = 372
    await setup_integration.runtime_data.async_refresh()
    await call(hass, "select", "select_option", entity_id("select", "bypass_mode"), option="manual")
    assert fake_unit.writes == [("hr", 415, 372)]


async def test_bypass_choosing_manual_again_writes_nothing(hass, setup_integration, fake_unit, entity_id):
    mode = entity_id("select", "bypass_mode")
    await call(hass, "number", "set_value", entity_id("number", "bypass_position"), value=80)
    assert fake_unit.writes == [("hr", 415, 800)]
    await setup_integration.runtime_data.async_refresh()
    assert hass.states.get(mode).state == "manual"
    fake_unit.writes.clear()
    await call(hass, "select", "select_option", mode, option="manual")
    assert fake_unit.writes == []  # the 80 % you set stays


async def test_bypass_auto_hands_control_back(hass, setup_integration, fake_unit, entity_id):
    coordinator = setup_integration.runtime_data
    await call(hass, "number", "set_value", entity_id("number", "bypass_position"), value=50)
    await coordinator.async_refresh()
    fake_unit.writes.clear()
    await call(hass, "select", "select_option", entity_id("select", "bypass_mode"), option="auto")
    assert fake_unit.writes == [("hr", 415, -1)]
    await coordinator.async_refresh()
    assert state(hass, entity_id, "select", "bypass_mode").state == "auto"
    assert state(hass, entity_id, "number", "bypass_position").state == "25.0"


async def test_bypass_auto_is_written_even_before_ha_has_seen_the_hold(hass, setup_integration, fake_unit, entity_id):
    # A write a moment earlier holds back the refresh, so HA still shows Auto after the slider moved.
    await call(hass, "number", "set_value", entity_id("number", "speed_2_setpoint"), value=22)
    await call(hass, "number", "set_value", entity_id("number", "bypass_position"), value=60)
    mode = entity_id("select", "bypass_mode")
    assert hass.states.get(mode).state == "auto"
    await call(hass, "select", "select_option", mode, option="auto")
    assert fake_unit.hr[415] == -1  # Auto is the way out of a hold: never skip it


async def test_bypass_manual_keeps_an_out_of_range_live_position_in_range(hass, setup_integration, fake_unit,
                                                                          entity_id):
    fake_unit.ir[93] = 1005  # a reading just past fully open
    await setup_integration.runtime_data.async_refresh()
    await call(hass, "select", "select_option", entity_id("select", "bypass_mode"), option="manual")
    assert fake_unit.writes == [("hr", 415, 1000)]


async def test_bypass_read_failure_leaves_the_rest_working(hass, fake_unit, config_entry, entity_id):
    reachable = fake_unit.read_holding

    def refuse_415(addr, count):
        if addr == 415:
            raise ModbusError("device rejected function 3 (exception code 2)")
        return reachable(addr, count)

    fake_unit.read_holding = refuse_415
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, entity_id, "select", "bypass_mode").state == STATE_UNKNOWN
    assert state(hass, entity_id, "number", "bypass_position").state == "25.0"  # live position
    assert state(hass, entity_id, "number", "supply_fan_power_speed_1").state == "25.0"

    fake_unit.read_holding = reachable
    await config_entry.runtime_data.async_refresh()  # tried again on the next poll
    assert state(hass, entity_id, "select", "bypass_mode").state == "auto"


async def test_settings_are_reread_when_the_unit_is_back_after_an_outage(hass, setup_integration, fake_unit):
    coordinator = setup_integration.runtime_data
    fake_unit.offline = True
    for _ in range(3):  # long enough to go unavailable, as in a power cut
        await coordinator.async_refresh()
    fake_unit.offline = False
    fake_unit.reads = 0
    await coordinator.async_refresh()
    assert fake_unit.reads == 6 + 5  # a hold may have ended with the power: read HR415 now


async def test_bypass_needs_the_adjuster_pin_when_locked(hass, setup_integration, fake_unit, entity_id):
    fake_unit.ir[106] = 0
    await setup_integration.runtime_data.async_refresh()
    with pytest.raises(ServiceValidationError, match="locked"):
        await call(hass, "number", "set_value", entity_id("number", "bypass_position"), value=100)
    with pytest.raises(ServiceValidationError, match="locked"):
        await call(hass, "select", "select_option", entity_id("select", "bypass_mode"), option="manual")
    assert fake_unit.writes == []


async def test_weekly_schedule_sensor(hass, setup_integration, entity_id):
    schedule = state(hass, entity_id, "sensor", "weekly_schedule")
    assert schedule.state == "1"  # events that are on
    assert schedule.attributes["events"] == [
        {"event": 1, "enabled": False, "time": "07:00", "days": ["mon", "tue", "wed", "thu", "fri"],
         "speed": 2, "temperature": "auto"},
        {"event": 2, "enabled": True, "time": "22:30", "days": ["sat", "sun"],
         "speed": 1, "temperature": "eco"},
    ]


async def test_schedule_event_added_changed_and_deleted(hass, setup_integration, fake_unit, entity_id):
    coordinator = setup_integration.runtime_data
    await action(hass, "set_schedule_event", event=3, time="06:45", days=["mon", "wed"], speed=3,
                 temperature="21.5")
    assert set(fake_unit.writes) == {("hr", 262, 1), ("hr", 263, 3), ("hr", 264, 215),
                                     ("hr", 265, 5), ("hr", 266, 6), ("hr", 267, 45)}
    fake_unit.writes.clear()
    await action(hass, "set_schedule_event", event=1, enabled=True)
    await action(hass, "set_schedule_event", event=2, temperature="auto")
    await action(hass, "delete_schedule_event", event=2)
    assert fake_unit.writes == [("hr", 250, 1), ("hr", 258, -1), ("hr", 256, -1)]

    await coordinator.async_refresh()
    events = state(hass, entity_id, "sensor", "weekly_schedule").attributes["events"]
    assert [e["event"] for e in events] == [1, 3]
    assert events[1] == {"event": 3, "enabled": True, "time": "06:45", "days": ["mon", "wed"],
                         "speed": 3, "temperature": 21.5}


async def test_new_schedule_event_needs_time_days_and_speed(hass, setup_integration, fake_unit):
    with pytest.raises(ServiceValidationError, match="time, days, speed"):
        await action(hass, "set_schedule_event", event=4, enabled=True)
    assert fake_unit.writes == []


async def test_holidays(hass, setup_integration, fake_unit, entity_id):
    coordinator = setup_integration.runtime_data
    await action(hass, "set_holiday", holiday=1, start="2026-12-24 10:00:00",
                 end="2026-12-27 18:00:00", mode="stand_by")
    assert set(fake_unit.writes) == {("hr", 210, 1), ("hr", 211, 12), ("hr", 212, 24), ("hr", 213, 10),
                                     ("hr", 214, 12), ("hr", 215, 27), ("hr", 216, 18), ("hr", 217, 0)}
    await coordinator.async_refresh()
    holidays = state(hass, entity_id, "sensor", "holidays")
    assert holidays.state == "1"
    assert holidays.attributes["holidays"] == [
        {"holiday": 1, "enabled": True, "start": "12-24 10:00", "end": "12-27 18:00", "mode": "stand_by"},
    ]
    fake_unit.writes.clear()
    await action(hass, "delete_holiday", holiday=1)
    assert fake_unit.writes == [("hr", 210, -1)]


async def test_last_alarm_sensor(hass, setup_integration, fake_unit, entity_id):
    last = state(hass, entity_id, "sensor", "last_alarm")
    assert last.attributes["alarm"] == "W.08 Warning! Too low supply temperature"
    assert last.attributes["history"] == [
        "2026-09-26 03:12 W.08 Warning! Too low supply temperature",
        "2026-09-25 02:40 W.08 Warning! Too low supply temperature",
    ]
    assert last.state not in ("unknown", "unavailable")


async def test_a_new_alarm_rereads_the_alarm_log(hass, setup_integration, fake_unit, entity_id):
    fake_unit.alarm_log[1] = [26, 11, 2, 9, 30, 38] + fake_unit.alarm_log[1][:54]
    fake_unit.di[38] = 1
    await setup_integration.runtime_data.async_refresh()
    last = state(hass, entity_id, "sensor", "last_alarm")
    assert last.attributes["alarm"] == "A.38 Alarm! Supply fan failure"


async def test_alarm_history_action_reads_older_pages(hass, setup_integration, fake_unit):
    response = await hass.services.async_call(DOMAIN, "get_alarm_history", {"page": 2},
                                              blocking=True, return_response=True)
    assert response == {"events": [{"time": "2026-08-21 04:00", "code": 8, "label": "W.08",
                                    "text": "Warning! Too low supply temperature", "level": "warning"}]}
    assert fake_unit.writes == [("hr", 330, 2), ("hr", 330, 1)]  # back on the newest page


async def test_fan_power_needs_the_adjuster_pin_when_locked(hass, setup_integration, fake_unit, entity_id):
    coordinator = setup_integration.runtime_data
    power = entity_id("number", "supply_fan_power_speed_1")
    fake_unit.ir[106] = 0
    await coordinator.async_refresh()
    with pytest.raises(ServiceValidationError, match="locked"):
        await call(hass, "number", "set_value", power, value=30)
    assert fake_unit.writes == []

    await action(hass, "unlock", pin=str(PIN))
    await call(hass, "number", "set_value", power, value=30)
    assert fake_unit.writes == [("hr", 198, PIN), ("hr", 450, 300)]

    # The unit locks itself again after a while; the PIN is remembered until restart.
    fake_unit.writes.clear()
    fake_unit.ir[106] = 0
    await coordinator.async_refresh()
    await call(hass, "number", "set_value", power, value=35)
    assert fake_unit.writes == [("hr", 198, PIN), ("hr", 450, 350)]


async def test_wrong_pin_is_refused(hass, setup_integration, fake_unit):
    fake_unit.ir[106] = 0
    with pytest.raises(ServiceValidationError, match="PIN not accepted"):
        await action(hass, "unlock", pin="1111")


async def test_actions_pick_the_only_unit_or_the_named_one(hass, setup_integration, fake_unit):
    await action(hass, "delete_holiday", holiday=2, config_entry_id=setup_integration.entry_id)
    assert fake_unit.writes == [("hr", 218, -1)]
    with pytest.raises(ServiceValidationError, match="not set up"):
        await action(hass, "delete_holiday", holiday=2, config_entry_id="nope")


async def test_every_entity_and_action_has_a_translation(hass, setup_integration):
    strings = json.loads((ROOT / "custom_components/salda_smarty/translations/en.json").read_text())
    entries = er.async_entries_for_config_entry(er.async_get(hass), setup_integration.entry_id)
    missing = [e.entity_id for e in entries
               if e.translation_key not in strings["entity"].get(e.domain, {})]
    assert missing == []
    services = yaml.safe_load((ROOT / "custom_components/salda_smarty/services.yaml").read_text())
    assert set(services) == set(hass.services.async_services_for_domain(DOMAIN))
    for name, spec in services.items():
        assert set(spec.get("fields", {})) <= set(strings["services"][name]["fields"]), name
