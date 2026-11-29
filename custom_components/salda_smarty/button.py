"""Reset the filter timer, reset alarms, set the unit's clock."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity

# Description key = the unit.run_command action.
DESCRIPTIONS = (
    ButtonEntityDescription(
        key="reset_filters", translation_key="reset_filters", entity_category=EntityCategory.CONFIG
    ),
    ButtonEntityDescription(
        key="reset_alarms", translation_key="reset_alarms", entity_category=EntityCategory.CONFIG
    ),
    ButtonEntityDescription(
        key="sync_clock", translation_key="sync_clock", entity_category=EntityCategory.CONFIG
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(SaldaButton(entry.runtime_data, desc) for desc in DESCRIPTIONS)


class SaldaButton(SaldaEntity, ButtonEntity):
    def __init__(self, coordinator: SaldaCoordinator, description: ButtonEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.coordinator.async_command(self.entity_description.key)
