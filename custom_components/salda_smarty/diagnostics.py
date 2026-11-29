"""Diagnostics download: the decoded state, settings and alarm log from the last poll."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import SaldaConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SaldaConfigEntry
) -> dict[str, Any]:
    data = entry.runtime_data.data
    return {
        "entry": {
            "data": async_redact_data(entry.data, {CONF_HOST}),
            "options": dict(entry.options),
        },
        "state": data.state,
        "settings": data.settings,
        "alarm_history": data.history,
    }
