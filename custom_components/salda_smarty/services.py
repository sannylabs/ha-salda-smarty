"""Actions: weekly schedule events, holidays, older alarm-log pages, the adjuster PIN."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from . import schedule
from .const import DOMAIN
from .coordinator import SaldaCoordinator

CONF_CONFIG_ENTRY_ID = "config_entry_id"

_ENTRY = {vol.Optional(CONF_CONFIG_ENTRY_ID): cv.string}


def _temperature(value):
    """'auto', 'eco' (energy saving) or a setpoint in °C."""
    if value in ("auto", "eco"):
        return value
    return vol.All(vol.Coerce(float), vol.Range(min=16, max=30))(value)


_EVENT = {**_ENTRY, vol.Required("event"): vol.All(vol.Coerce(int), vol.In(schedule.EVENTS))}
_HOLIDAY = {**_ENTRY, vol.Required("holiday"): vol.All(vol.Coerce(int), vol.In(schedule.HOLIDAYS))}

SCHEMAS = {
    "set_schedule_event": vol.Schema({
        **_EVENT,
        vol.Optional("enabled"): cv.boolean,
        vol.Optional("time"): cv.time,
        vol.Optional("days"): vol.All(cv.ensure_list, [vol.In(schedule.DAYS)]),
        vol.Optional("speed"): vol.All(vol.Coerce(int), vol.Range(min=0, max=3)),
        vol.Optional("temperature"): _temperature,
    }),
    "delete_schedule_event": vol.Schema(_EVENT),
    "set_holiday": vol.Schema({
        **_HOLIDAY,
        vol.Optional("enabled"): cv.boolean,
        vol.Optional("start"): cv.datetime,
        vol.Optional("end"): cv.datetime,
        vol.Optional("mode"): vol.In(list(schedule.MODE_OPTIONS.values())),
    }),
    "delete_holiday": vol.Schema(_HOLIDAY),
    "get_alarm_history": vol.Schema(
        {**_ENTRY, vol.Optional("page", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=5))}
    ),
    "unlock": vol.Schema(
        {**_ENTRY, vol.Required("pin"): vol.All(cv.string, vol.Match(r"^\d{1,4}$"), vol.Coerce(int))}
    ),
}


def _coordinator(call: ServiceCall) -> SaldaCoordinator:
    """The unit named by config_entry_id, or the only one set up."""
    entry_id = call.data.get(CONF_CONFIG_ENTRY_ID)
    entries = [
        entry
        for entry in call.hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED and entry_id in (None, entry.entry_id)
    ]
    if not entries:
        raise ServiceValidationError("That Salda Smarty unit is not set up (or not loaded)")
    if len(entries) > 1:
        raise ServiceValidationError("Several Salda Smarty units are set up; choose one with config_entry_id")
    return entries[0].runtime_data


async def _set_schedule_event(call: ServiceCall) -> None:
    coordinator = _coordinator(call)
    await coordinator.async_set_settings(
        schedule.event_changes(coordinator.data.settings, call.data["event"], call.data)
    )


async def _delete_schedule_event(call: ServiceCall) -> None:
    await _coordinator(call).async_set_settings({f"week.{call.data['event']}.state": -1})


async def _set_holiday(call: ServiceCall) -> None:
    coordinator = _coordinator(call)
    await coordinator.async_set_settings(
        schedule.holiday_changes(coordinator.data.settings, call.data["holiday"], call.data)
    )


async def _delete_holiday(call: ServiceCall) -> None:
    await _coordinator(call).async_set_settings({f"holiday.{call.data['holiday']}.state": -1})


async def _get_alarm_history(call: ServiceCall) -> ServiceResponse:
    return {"events": await _coordinator(call).async_alarm_history(call.data["page"])}


async def _unlock(call: ServiceCall) -> None:
    await _coordinator(call).async_unlock(call.data["pin"])


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    for name, handler in (
        ("set_schedule_event", _set_schedule_event),
        ("delete_schedule_event", _delete_schedule_event),
        ("set_holiday", _set_holiday),
        ("delete_holiday", _delete_holiday),
        ("unlock", _unlock),
    ):
        hass.services.async_register(DOMAIN, name, handler, schema=SCHEMAS[name])
    hass.services.async_register(
        DOMAIN,
        "get_alarm_history",
        _get_alarm_history,
        schema=SCHEMAS["get_alarm_history"],
        supports_response=SupportsResponse.ONLY,
    )
