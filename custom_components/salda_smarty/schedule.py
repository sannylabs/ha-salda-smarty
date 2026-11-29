"""Weekly schedule events and holidays: readable form for sensors, settings for actions.

Both live in unit.FIELDS as week.<1-10>.* and holiday.<1-5>.*; state -1 means the slot
is empty, 0 off, 1 on.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import slugify

from .salda import unit

EVENTS = range(1, 11)
HOLIDAYS = range(1, 6)
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # bit 0 of the days mask = Monday
MODE_OPTIONS = {n: slugify(name) for n, name in unit.MODES.items()}

Settings = dict[str, Any]


def events(settings: Settings) -> list[dict[str, Any]]:
    out = []
    for i in EVENTS:
        p = f"week.{i}."
        if settings.get(p + "state", -1) == -1:
            continue
        out.append({
            "event": i,
            "enabled": settings[p + "state"] == 1,
            "time": f"{settings[p + 'hour']:02d}:{settings[p + 'minute']:02d}",
            "days": [day for bit, day in enumerate(DAYS) if settings[p + "days"] >> bit & 1],
            "speed": settings[p + "speed"],
            "temperature": settings[p + "temp"],
        })
    return out


def holidays(settings: Settings) -> list[dict[str, Any]]:
    out = []
    for i in HOLIDAYS:
        p = f"holiday.{i}."
        if settings.get(p + "state", -1) == -1:
            continue
        when = {
            edge: f"{settings[f'{p}{edge}_month']:02d}-{settings[f'{p}{edge}_day']:02d} "
                  f"{settings[f'{p}{edge}_hour']:02d}:00"
            for edge in ("start", "end")
        }
        out.append({
            "holiday": i,
            "enabled": settings[p + "state"] == 1,
            **when,
            "mode": MODE_OPTIONS.get(settings[p + "mode"], str(settings[p + "mode"])),
        })
    return out


def _required(slot: str, given: dict[str, Any], names: tuple[str, ...]) -> None:
    missing = [n for n in names if n not in given]
    if missing:
        raise ServiceValidationError(f"{slot} is empty, so give {', '.join(missing)} too")


def event_changes(settings: Settings, event: int, given: dict[str, Any]) -> Settings:
    """Settings for one weekly event from the action's fields; only given fields change."""
    p = f"week.{event}."
    new = settings[p + "state"] == -1
    if new:
        _required(f"Event {event}", given, ("time", "days", "speed"))
    changes: Settings = {}
    if "enabled" in given or new:
        changes[p + "state"] = 1 if given.get("enabled", True) else 0
    if "time" in given:
        at: time = given["time"]
        changes[p + "hour"], changes[p + "minute"] = at.hour, at.minute
    if "days" in given:
        changes[p + "days"] = sum(1 << DAYS.index(day) for day in set(given["days"]))
    if "speed" in given:
        changes[p + "speed"] = given["speed"]
    if "temperature" in given or new:
        changes[p + "temp"] = given.get("temperature", "auto")
    return changes


def holiday_changes(settings: Settings, holiday: int, given: dict[str, Any]) -> Settings:
    """Settings for one holiday from the action's fields; the year of start/end is ignored."""
    p = f"holiday.{holiday}."
    new = settings[p + "state"] == -1
    if new:
        _required(f"Holiday {holiday}", given, ("start", "end"))
    changes: Settings = {}
    if "enabled" in given or new:
        changes[p + "state"] = 1 if given.get("enabled", True) else 0
    for edge in ("start", "end"):
        if edge in given:
            at: datetime = given[edge]
            changes[f"{p}{edge}_month"] = at.month
            changes[f"{p}{edge}_day"] = at.day
            changes[f"{p}{edge}_hour"] = at.hour
    if "mode" in given or new:
        mode = given.get("mode", MODE_OPTIONS[1])
        changes[p + "mode"] = next(n for n, slug in MODE_OPTIONS.items() if slug == mode)
    return changes
