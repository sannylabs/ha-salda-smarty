"""Night cooling start and stop times."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(SaldaNightCoolingTime(coordinator, edge) for edge in ("start", "stop"))


class SaldaNightCoolingTime(SaldaEntity, TimeEntity):
    """Hour and minute settings (night_cooling.<edge>_hour / _minute) as one time."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: SaldaCoordinator, edge: str) -> None:
        super().__init__(coordinator, f"night_cooling_{edge}")
        self._attr_translation_key = f"night_cooling_{edge}"
        self._prefix = f"night_cooling.{edge}_"

    @property
    def native_value(self) -> time:
        settings = self.coordinator.data.settings
        return time(settings[self._prefix + "hour"], settings[self._prefix + "minute"])

    async def async_set_value(self, value: time) -> None:
        await self.coordinator.async_set_settings(
            {self._prefix + "hour": value.hour, self._prefix + "minute": value.minute}
        )
