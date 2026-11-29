"""Active alarms (A.xx, unit stopped or at risk), warnings (W.xx), boost, and the pre-heater.

Names match the built-in Smarty integration, so entity ids carry over.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity

# Description key = the alarm level from unit.decode.
DESCRIPTIONS = (
    BinarySensorEntityDescription(
        key="alarm", translation_key="alarm", device_class=BinarySensorDeviceClass.PROBLEM
    ),
    BinarySensorEntityDescription(
        key="warning", translation_key="warning", device_class=BinarySensorDeviceClass.PROBLEM
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            *(SaldaAlarmSensor(coordinator, desc) for desc in DESCRIPTIONS),
            SaldaBoostState(coordinator),
            SaldaPreHeater(coordinator),
        ]
    )


class SaldaAlarmSensor(SaldaEntity, BinarySensorEntity):
    """On while any alarm of this level is active; lists them as an attribute."""

    def __init__(
        self, coordinator: SaldaCoordinator, description: BinarySensorEntityDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def _active(self) -> list[dict[str, Any]]:
        level = self.entity_description.key
        return [a for a in self.coordinator.data.state["alarms"] if a["level"] == level]

    @property
    def is_on(self) -> bool:
        return bool(self._active)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"active": [f"{a['label']} {a['text']}" for a in self._active]}


class SaldaBoostState(SaldaEntity, BinarySensorEntity):
    """Read-only boost state (the Boost switch also controls it)."""

    _attr_translation_key = "boost_state"

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "boost_state")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.state["boost"]["active"]


class SaldaPreHeater(SaldaEntity, BinarySensorEntity):
    """On while the electric pre-heater heats: control output above 0 and power line on."""

    _attr_translation_key = "pre_heater"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "pre_heater")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.state["preheater"]["on"]
