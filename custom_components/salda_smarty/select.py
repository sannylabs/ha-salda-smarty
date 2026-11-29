"""Season mode (summer, winter, by date, by outdoor temperature) and bypass mode (auto, manual)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from .coordinator import SaldaConfigEntry, SaldaCoordinator
from .entity import SaldaEntity
from .salda import unit

SEASON_OPTIONS = {n: slugify(name) for n, name in unit.SEASONS.items()}

BYPASS_OPTIONS = ("auto", "manual")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SaldaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([SaldaSeasonSelect(entry.runtime_data), SaldaBypassModeSelect(entry.runtime_data)])


class SaldaSeasonSelect(SaldaEntity, SelectEntity):
    _attr_translation_key = "season_mode"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(SEASON_OPTIONS.values())

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "season_mode")

    @property
    def current_option(self) -> str | None:
        return SEASON_OPTIONS.get(self.coordinator.data.state["season"])

    async def async_select_option(self, option: str) -> None:
        season = next(n for n, slug in SEASON_OPTIONS.items() if slug == option)
        await self.coordinator.async_command("set_season", season)


class SaldaBypassModeSelect(SaldaEntity, SelectEntity):
    """Auto lets the unit run the bypass damper; Manual holds it (unit.FIELDS "bypass.position").

    Manual stays until Auto is chosen again: nothing switches it back. The position is set
    with the Bypass position number.
    """

    _attr_translation_key = "bypass_mode"
    _attr_options = list(BYPASS_OPTIONS)

    def __init__(self, coordinator: SaldaCoordinator) -> None:
        super().__init__(coordinator, "bypass_mode")

    @property
    def current_option(self) -> str | None:
        position = self.coordinator.data.settings.get("bypass.position")
        if position is None:
            return None
        return "auto" if position == "auto" else "manual"

    async def async_select_option(self, option: str) -> None:
        if option == "auto":
            # Always written: HA's copy of HR415 can be minutes old, and Auto is the only way
            # out of a hold, so it must never be skipped as "already Auto".
            await self.coordinator.async_set_settings({"bypass.position": "auto"})
        elif self.current_option != "manual":
            # Manual holds the damper where it is now; the slider moves it from there.
            # Choosing Manual again must not move a damper you set by hand.
            position = min(max(self.coordinator.data.state["recovery"]["bypass"], 0), 100)
            await self.coordinator.async_set_settings({"bypass.position": position})
