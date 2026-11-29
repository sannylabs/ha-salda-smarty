"""Base entity: one device per config entry."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SaldaCoordinator


class SaldaEntity(CoordinatorEntity[SaldaCoordinator]):
    """Entity backed by the unit's latest poll."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SaldaCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        # The unit reports no serial number (IR107-111 "AHU ID" read 0), so entities
        # are keyed to the config entry.
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer="Salda",
            model="Smarty",
            name=entry.title,
            sw_version=str(coordinator.data.state["software"]),
        )
