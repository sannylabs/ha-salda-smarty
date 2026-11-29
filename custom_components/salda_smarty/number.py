"""Supply temperature setpoint per speed, boost duration, and the numeric unit settings."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity
from .salda import unit


@dataclass(frozen=True, kw_only=True)
class SaldaSettingDescription(NumberEntityDescription):
    """A number backed by one unit.FIELDS setting; min/max come from the field."""

    setting: str
    entity_category: EntityCategory | None = EntityCategory.CONFIG
    mode: NumberMode | None = NumberMode.BOX
    # Only offered if the unit reports this sensor (state path), e.g. extract humidity.
    needs: tuple[str, str] | None = None


def _temperature(key: str, setting: str, step: float = 0.1, **kw) -> SaldaSettingDescription:
    return SaldaSettingDescription(
        key=key,
        translation_key=key,
        setting=setting,
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_step=step,
        **kw,
    )


def _plain(key: str, setting: str, unit_of_measurement: str | None = None, **kw) -> SaldaSettingDescription:
    return SaldaSettingDescription(
        key=key,
        translation_key=key,
        setting=setting,
        native_unit_of_measurement=unit_of_measurement,
        native_step=1,
        **kw,
    )


_EXTRACT_RH = ("humidity", "extract")

SETTINGS: tuple[SaldaSettingDescription, ...] = (
    _plain("winter_start_month", "season.winter_start_month"),
    _plain("winter_start_day", "season.winter_start_day"),
    _plain("winter_end_month", "season.winter_end_month"),
    _plain("winter_end_day", "season.winter_end_day"),
    _temperature("season_temperature_limit", "season.limit", step=1),
    _temperature("season_setpoint_correction", "season.correction"),
    _plain("humidity_summer_setpoint", "humidity.summer", PERCENTAGE, needs=_EXTRACT_RH),
    _plain("humidity_winter_setpoint", "humidity.winter", PERCENTAGE, needs=_EXTRACT_RH),
    _plain("humidity_boost_duration", "humidity.boost_minutes", UnitOfTime.MINUTES,
           device_class=NumberDeviceClass.DURATION, needs=_EXTRACT_RH),
    _plain("dryness_protection_limit", "dryness.limit", PERCENTAGE, needs=_EXTRACT_RH),
    _temperature("night_cooling_extract_start", "night_cooling.extract_start"),
    _temperature("night_cooling_extract_stop", "night_cooling.extract_stop"),
    _temperature("night_cooling_outdoor_stop", "night_cooling.outdoor_stop"),
    _temperature("night_cooling_supply_setpoint", "night_cooling.supply_setpoint"),
    # Fan power per speed (adjuster level). The unit refuses a speed below the one before it.
    *(
        _plain(f"{side}_fan_power_{name}", f"airflow.{side}.{n}", PERCENTAGE, mode=NumberMode.SLIDER)
        for side in ("supply", "extract")
        for n, name in ((1, "speed_1"), (2, "speed_2"), (3, "speed_3"), (4, "boost"))
    ),
    # Sensor corrections (adjuster level): rarely needed, and they shift the readings.
    *(
        _temperature(f"{name}_temperature_correction", f"calibration.{name}",
                     entity_registry_enabled_default=False,
                     needs=None if name in ("supply", "extract", "outdoor") else ("temperature", name))
        for name in ("supply", "extract", "outdoor", "exhaust", "after_hx")
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    state = coordinator.data.state
    async_add_entities(
        [
            *(SaldaSetpoint(coordinator, speed) for speed in (1, 2, 3)),
            SaldaBoostDuration(coordinator),
            SaldaBypassPosition(coordinator),
            *(
                SaldaSettingNumber(coordinator, desc)
                for desc in SETTINGS
                if desc.needs is None or state[desc.needs[0]][desc.needs[1]] is not None
            ),
        ]
    )


class SaldaSetpoint(SaldaEntity, NumberEntity):
    """Setpoint for one speed. Speeds 1-2 may be in "energy saving" (no setpoint): unknown."""

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = 16
    _attr_native_max_value = 30
    _attr_native_step = 0.5

    def __init__(self, coordinator: SaldaCoordinator, speed: int) -> None:
        super().__init__(coordinator, f"speed_{speed}_setpoint")
        self._attr_translation_key = f"speed_{speed}_setpoint"
        self._speed = speed

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.state["setpoints"][str(self._speed)]

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_command("set_setpoint", {"mode": self._speed, "temp": value})


class SaldaBoostDuration(SaldaEntity, NumberEntity):
    """How long boost runs once started."""

    _attr_translation_key = "boost_duration"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = 1
    _attr_native_max_value = 300
    _attr_native_step = 1

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "boost_duration")

    @property
    def native_value(self) -> float:
        return round(self.coordinator.data.state["boost"]["duration"] / 60, 1)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_command("set_boost_minutes", round(value))


class SaldaBypassPosition(SaldaEntity, NumberEntity):
    """Bypass damper opening. Setting it holds the damper there (Bypass mode: Manual).

    Shows the held position in Manual and the damper's live position in Auto.
    """

    _attr_translation_key = "bypass_position"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "bypass_position")

    @property
    def native_value(self) -> float | None:
        held = self.coordinator.data.settings.get("bypass.position")
        if held is None or held == "auto":
            return self.coordinator.data.state["recovery"]["bypass"]
        return held

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_settings({"bypass.position": round(value)})


class SaldaSettingNumber(SaldaEntity, NumberEntity):
    """A numeric unit.FIELDS setting, validated and written by the coordinator."""

    entity_description: SaldaSettingDescription

    def __init__(self, coordinator: SaldaCoordinator, description: SaldaSettingDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        field = unit.FIELDS[description.setting]
        self._attr_native_min_value = field.lo
        self._attr_native_max_value = field.hi

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.settings.get(self.entity_description.setting)

    async def async_set_native_value(self, value: float) -> None:
        if self.entity_description.native_step == 1:
            value = round(value)
        await self.coordinator.async_set_settings({self.entity_description.setting: value})
