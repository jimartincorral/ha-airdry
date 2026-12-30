"""Select platform for AirDry."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .const import LOAD_NORMAL, LOAD_SIZE_MEDIUM, LOAD_SIZES, LOAD_TYPES
from .coordinator import AirDryCoordinator
from .entity import AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AirDry load type and size selectors per zone."""
    coordinator = entry.runtime_data
    if not coordinator.data:
        return

    for zone_id in coordinator.data.zones:
        async_add_entities(
            [
                AirDryLoadTypeSelect(coordinator, zone_id),
                AirDryLoadSizeSelect(coordinator, zone_id),
            ],
            config_subentry_id=zone_id,
        )


class AirDryLoadTypeSelect(AirDryZoneEntity, SelectEntity):
    """Select the laundry load type for the next load in a drying zone."""

    _attr_translation_key = "load_type"
    _attr_options = list(LOAD_TYPES)
    _attr_icon = "mdi:hanger"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "load_type")

    @property
    def current_option(self) -> str:
        zone = self.zone_data
        return zone.next_load_type if zone else LOAD_NORMAL

    async def async_select_option(self, option: str) -> None:
        """Persist the chosen load type."""
        await self.coordinator.async_set_load_type(self._zone_id, option)


class AirDryLoadSizeSelect(AirDryZoneEntity, SelectEntity):
    """Select how much laundry the next load in a drying zone is."""

    _attr_translation_key = "load_size"
    _attr_options = list(LOAD_SIZES)
    _attr_icon = "mdi:basket-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "load_size")

    @property
    def current_option(self) -> str:
        zone = self.zone_data
        return zone.next_load_size if zone else LOAD_SIZE_MEDIUM

    async def async_select_option(self, option: str) -> None:
        """Persist the chosen load size."""
        await self.coordinator.async_set_load_size(self._zone_id, option)
