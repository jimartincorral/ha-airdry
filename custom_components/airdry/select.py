"""Select platform for AirDry."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .const import LOAD_NORMAL, LOAD_TYPES
from .coordinator import AirDryCoordinator
from .entity import AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AirDry load type selectors per zone."""
    coordinator = entry.runtime_data
    if not coordinator.data:
        return

    for zone_id in coordinator.data.zones:
        async_add_entities(
            [AirDryLoadTypeSelect(coordinator, zone_id)],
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
