"""Temperatures, fans, airflow, heat recovery, filters, state and alarms; the alarm log,
weekly schedule and holidays."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util, slugify

from . import schedule
from .coordinator import SaldaConfigEntry, SaldaCoordinator, SaldaData
from .entity import SaldaEntity
from .salda import unit

STATE_OPTIONS = {n: slugify(name) for n, name in unit.STATES.items()}
ACCESS_OPTIONS = {n: slugify(name) for n, name in unit.ACCESS_LEVELS.items()}

State = dict[str, Any]


@dataclass(frozen=True, kw_only=True)
class SaldaSensorDescription(SensorEntityDescription):
    value_fn: Callable[[State], StateType]
    attrs_fn: Callable[[State], dict[str, Any]] | None = None
    # Sensors that are not fitted read 0 (decoded as None); only create them if the
    # unit reports a value when Home Assistant starts.
    optional: bool = False


def _temperature(key: str, value_fn: Callable[[State], StateType], **kw) -> SaldaSensorDescription:
    return SaldaSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=value_fn,
        **kw,
    )


def _fan(side: str) -> list[SaldaSensorDescription]:
    return [
        SaldaSensorDescription(
            key=f"{side}_fan_speed",
            translation_key=f"{side}_fan_speed",
            native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=lambda s: s["air"][side]["rpm"],
        ),
        SaldaSensorDescription(
            key=f"{side}_fan_power",
            translation_key=f"{side}_fan_power",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=lambda s: s["air"][side]["percent"],
        ),
        SaldaSensorDescription(
            key=f"{side}_airflow",
            translation_key=f"{side}_airflow",
            device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
            native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=lambda s: s["air"][side]["m3h"],
        ),
        SaldaSensorDescription(
            key=f"{side}_duct_pressure",
            translation_key=f"{side}_duct_pressure",
            device_class=SensorDeviceClass.PRESSURE,
            native_unit_of_measurement=UnitOfPressure.PA,
            state_class=SensorStateClass.MEASUREMENT,
            entity_registry_enabled_default=False,
            value_fn=lambda s: s["pressure"][side],
        ),
    ]


def _pressure(key: str, source: str) -> SaldaSensorDescription:
    return SaldaSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.PA,
        state_class=SensorStateClass.MEASUREMENT,
        optional=True,
        value_fn=lambda s: s["pressure"][source],
    )


def _speed_airflow(side: str, flows: str) -> list[SaldaSensorDescription]:
    """Airflow the unit aims for at each speed (set by the fan power settings)."""
    return [
        SaldaSensorDescription(
            key=f"{side}_airflow_{name}",
            translation_key=f"{side}_airflow_{name}",
            device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
            native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda s, i=i: s[flows][i],
        )
        for i, name in enumerate(("speed_1", "speed_2", "speed_3", "boost"))
    ]


def _local_time(text: str) -> datetime | None:
    """A 'YYYY-MM-DD HH:MM' time from the unit, which keeps local time without a zone."""
    try:
        parsed = dt_util.parse_datetime(text)
    except ValueError:  # an impossible date, e.g. a clock reset by a power cut
        return None
    return parsed and parsed.replace(tzinfo=dt_util.get_default_time_zone())


def _alarm_attrs(s: State) -> dict[str, Any]:
    return {"alarms": [f"{a['label']} {a['text']}" for a in s["alarms"]]}


SENSORS: tuple[SaldaSensorDescription, ...] = (
    _temperature("supply_temperature", lambda s: s["temperature"]["supply"]),
    _temperature("extract_temperature", lambda s: s["temperature"]["extract"]),
    _temperature("outdoor_temperature", lambda s: s["temperature"]["outdoor"]),
    _temperature("exhaust_temperature", lambda s: s["temperature"]["exhaust"], optional=True),
    _temperature("after_hx_temperature", lambda s: s["temperature"]["after_hx"], optional=True),
    # The unit keeps reporting a required temperature in Stand-by; it means nothing then.
    _temperature(
        "required_supply_temperature",
        lambda s: s["required_supply"] if s["mode"] else None,
    ),
    *(
        SaldaSensorDescription(
            key=f"{side}_humidity",
            translation_key=f"{side}_humidity",
            device_class=SensorDeviceClass.HUMIDITY,
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            optional=True,
            value_fn=lambda s, side=side: s["humidity"][side],
        )
        for side in ("supply", "extract")
    ),
    *(
        SaldaSensorDescription(
            key=f"{side}_co2",
            translation_key=f"{side}_co2",
            device_class=SensorDeviceClass.CO2,
            # UnitOfRatio.PARTS_PER_MILLION on newer HA, CONCENTRATION_PARTS_PER_MILLION
            # (deprecated) on older; both are "ppm".
            native_unit_of_measurement="ppm",
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
            optional=True,
            value_fn=lambda s, side=side: s["co2"][side],
        )
        for side in ("supply", "extract")
    ),
    *_fan("supply"),
    *_fan("extract"),
    _pressure("supply_filter_pressure", "supply_filter"),
    _pressure("extract_filter_pressure", "extract_filter"),
    _pressure("heat_exchanger_pressure", "heat_exchanger"),
    _pressure("dx_coil_pressure", "dx_coil"),
    _pressure("supply_pressure_2", "supply_2"),
    _pressure("extract_pressure_2", "extract_2"),
    *_speed_airflow("supply", "speed_flows"),
    *_speed_airflow("extract", "speed_flows_extract"),
    # Reads 0 while running on a unit without an exhaust sensor (as on the 3X this was
    # built for), so it starts disabled.
    SaldaSensorDescription(
        key="heat_recovery_efficiency",
        translation_key="heat_recovery_efficiency",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s["recovery"]["efficiency"],
    ),
    SaldaSensorDescription(
        key="bypass_position",
        translation_key="bypass_position",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s["recovery"]["bypass"],
    ),
    SaldaSensorDescription(
        key="rotor_speed",
        translation_key="rotor_speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s["recovery"]["rotor_rpm"],
    ),
    SaldaSensorDescription(
        key="filter_days_left",
        translation_key="filter_days_left",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        value_fn=lambda s: s["filter_days_left"],
    ),
    SaldaSensorDescription(
        key="boost_time_left",
        translation_key="boost_time_left",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda s: s["boost"]["seconds_left"],
    ),
    SaldaSensorDescription(
        key="unit_state",
        translation_key="unit_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(STATE_OPTIONS.values()),
        value_fn=lambda s: STATE_OPTIONS.get(s["state"]),
    ),
    SaldaSensorDescription(
        key="active_alarms",
        translation_key="active_alarms",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: len(s["alarms"]),
        attrs_fn=_alarm_attrs,
    ),
    SaldaSensorDescription(
        key="clock_drift",
        translation_key="clock_drift",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["clock_drift"],
    ),
    SaldaSensorDescription(
        key="unit_clock",
        translation_key="unit_clock",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: _local_time(s["clock"]),
    ),
    SaldaSensorDescription(
        key="access_level",
        translation_key="access_level",
        device_class=SensorDeviceClass.ENUM,
        options=list(ACCESS_OPTIONS.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: ACCESS_OPTIONS.get(s["access_level"]),
    ),
    SaldaSensorDescription(
        key="working_days",
        translation_key="working_days",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s["working_days"],
    ),
)


@dataclass(frozen=True, kw_only=True)
class SaldaDataSensorDescription(SensorEntityDescription):
    """A sensor built from settings or the alarm log rather than the live state."""

    value_fn: Callable[[SaldaData], StateType | datetime]
    attrs_fn: Callable[[SaldaData], dict[str, Any]]


def _last_alarm(d: SaldaData) -> datetime | None:
    return _local_time(d.history[0]["time"]) if d.history else None


def _alarm_log_attrs(d: SaldaData) -> dict[str, Any]:
    newest = d.history[0] if d.history else None
    return {
        "alarm": newest and f"{newest['label']} {newest['text']}",
        "history": [f"{e['time']} {e['label']} {e['text']}" for e in d.history],
    }


DATA_SENSORS: tuple[SaldaDataSensorDescription, ...] = (
    SaldaDataSensorDescription(
        key="last_alarm",
        translation_key="last_alarm",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_last_alarm,
        attrs_fn=_alarm_log_attrs,
    ),
    SaldaDataSensorDescription(
        key="weekly_schedule",
        translation_key="weekly_schedule",
        value_fn=lambda d: sum(e["enabled"] for e in schedule.events(d.settings)),
        attrs_fn=lambda d: {"events": schedule.events(d.settings)},
    ),
    SaldaDataSensorDescription(
        key="holidays",
        translation_key="holidays",
        value_fn=lambda d: sum(h["enabled"] for h in schedule.holidays(d.settings)),
        attrs_fn=lambda d: {"holidays": schedule.holidays(d.settings)},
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
            *(
                SaldaSensor(coordinator, desc)
                for desc in SENSORS
                if not desc.optional or desc.value_fn(state) is not None
            ),
            *(SaldaDataSensor(coordinator, desc) for desc in DATA_SENSORS),
        ]
    )


class SaldaSensor(SaldaEntity, SensorEntity):
    entity_description: SaldaSensorDescription

    def __init__(self, coordinator: SaldaCoordinator, description: SaldaSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self.coordinator.data.state)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data.state)


class SaldaDataSensor(SaldaEntity, SensorEntity):
    entity_description: SaldaDataSensorDescription

    def __init__(self, coordinator: SaldaCoordinator, description: SaldaDataSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.attrs_fn(self.coordinator.data)
