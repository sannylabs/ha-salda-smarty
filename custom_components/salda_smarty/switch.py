"""Boost, energy saving on speeds 1-2, and the on/off user functions (night cooling,
humidity boost, dryness protection)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity

# Switch key -> unit.FIELDS setting name.
SETTING_SWITCHES = {
    "night_cooling": "night_cooling.enabled",
    "humidity_boost": "humidity.enabled",
    "dryness_protection": "dryness.enabled",
}
# These two act on extract humidity; only offer them if the unit has an RH sensor.
NEEDS_HUMIDITY = {"humidity_boost", "dryness_protection"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    has_rh = coordinator.data.state["humidity"]["extract"] is not None
    entities: list[SwitchEntity] = [SaldaBoostSwitch(coordinator)]
    entities.extend(SaldaEnergySavingSwitch(coordinator, speed) for speed in (1, 2))
    entities.extend(
        SaldaSettingSwitch(coordinator, key, setting)
        for key, setting in SETTING_SWITCHES.items()
        if has_rh or key not in NEEDS_HUMIDITY
    )
    async_add_entities(entities)


class SaldaBoostSwitch(SaldaEntity, SwitchEntity):
    """Boost for the configured duration; turning it off ends boost early."""

    _attr_translation_key = "boost"

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "boost")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.state["boost"]["active"]

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_command("boost_start")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_command("boost_stop")


class SaldaEnergySavingSwitch(SaldaEntity, SwitchEntity):
    """No temperature setpoint on this speed (stored as setpoint 0).

    Turning it off restores the setpoint the speed last had, or else Comfort's.
    """

    def __init__(self, coordinator: SaldaCoordinator, speed: int) -> None:
        super().__init__(coordinator, f"speed_{speed}_energy_saving")
        self._attr_translation_key = f"speed_{speed}_energy_saving"
        self._speed = speed
        self._last_setpoint = self._setpoint

    @property
    def _setpoint(self) -> float | None:
        return self.coordinator.data.state["setpoints"][str(self._speed)]

    @property
    def is_on(self) -> bool:
        return self._setpoint is None

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._setpoint is not None:
            self._last_setpoint = self._setpoint
        super()._handle_coordinator_update()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_command("set_setpoint", {"mode": self._speed, "temp": None})

    async def async_turn_off(self, **kwargs: Any) -> None:
        temp = self._last_setpoint or self.coordinator.data.state["setpoints"]["3"] or 21.0
        await self.coordinator.async_command("set_setpoint", {"mode": self._speed, "temp": temp})


class SaldaSettingSwitch(SaldaEntity, SwitchEntity):
    """A user-level on/off setting from unit.FIELDS."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: SaldaCoordinator, key: str, setting: str) -> None:
        super().__init__(coordinator, key)
        self.entity_description = SwitchEntityDescription(key=key, translation_key=key)
        self._setting = setting

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.settings[self._setting]

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_settings({self._setting: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_settings({self._setting: False})
