"""Ventilation: Stand-by or speed 1-3, with boost as a preset."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity

SPEED_RANGE = (1, 3)  # HR1: 0 Stand-by, 1 Building protection, 2 Economy, 3 Comfort
# Turning on without a speed (or straight into boost) always starts at speed 1, the lowest.
TURN_ON_SPEED = 1
PRESET_BOOST = "boost"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([SaldaFan(entry.runtime_data)])


class SaldaFan(SaldaEntity, FanEntity):
    """The unit's mode as a three-speed fan; off is Stand-by."""

    _attr_name = None
    _attr_translation_key = "ventilation"
    _attr_speed_count = 3
    _attr_preset_modes = [PRESET_BOOST]
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "ventilation")

    @property
    def _mode(self) -> int:
        return self.coordinator.data.state["mode"]

    @property
    def is_on(self) -> bool:
        return self._mode != 0

    @property
    def percentage(self) -> int:
        return ranged_value_to_percentage(SPEED_RANGE, self._mode) if self._mode else 0

    @property
    def preset_mode(self) -> str | None:
        return PRESET_BOOST if self.coordinator.data.state["boost"]["active"] else None

    async def async_set_percentage(self, percentage: int) -> None:
        speed = math.ceil(percentage_to_ranged_value(SPEED_RANGE, percentage)) if percentage else 0
        await self.coordinator.async_command("set_mode", speed)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if not self.is_on:
            await self.coordinator.async_command("set_mode", TURN_ON_SPEED)
        await self.coordinator.async_command("boost_start")

    async def async_turn_on(
        self, percentage: int | None = None, preset_mode: str | None = None, **kwargs: Any
    ) -> None:
        if preset_mode is not None:
            await self.async_set_preset_mode(preset_mode)
        elif percentage is not None:
            await self.async_set_percentage(percentage)
        else:
            await self.coordinator.async_command("set_mode", TURN_ON_SPEED)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_command("set_mode", 0)
