"""Switch platform for AirDry manual AC/fan boost toggles."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .coordinator import AirDryCoordinator
from .entity import AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up manual boost switches for zones without integrated AC/fan."""
    coordinator = entry.runtime_data
    if not coordinator.data:
        return

    for zone_id, zone in coordinator.data.zones.items():
        if zone.has_manual_boost:
            async_add_entities(
                [AirDryManualBoostSwitch(coordinator, zone_id)],
                config_subentry_id=zone_id,
            )


class AirDryManualBoostSwitch(AirDryZoneEntity, SwitchEntity):
    """Manual toggle indicating non-integrated AC or fan is running."""

    _attr_translation_key = "manual_boost"
    _attr_icon = "mdi:fan"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "manual_boost")

    @property
    def is_on(self) -> bool:
        zone = self.zone_data
        return bool(zone and zone.manual_boost)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Mark manual AC/fan boost as active."""
        await self.coordinator.async_set_manual_boost(self._zone_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Mark manual AC/fan boost as inactive."""
        await self.coordinator.async_set_manual_boost(self._zone_id, False)
