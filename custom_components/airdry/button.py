"""Button platform for AirDry."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .const import FEEDBACK_JUST_RIGHT
from .coordinator import AirDryCoordinator
from .entity import AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons of each zone."""
    coordinator = entry.runtime_data
    if not coordinator.data:
        return

    for zone_id in coordinator.data.zones:
        async_add_entities(
            [
                AirDryStartButton(coordinator, zone_id),
                AirDryMarkDryButton(coordinator, zone_id),
                AirDryStillDampButton(coordinator, zone_id),
            ],
            config_subentry_id=zone_id,
        )


class AirDryStartButton(AirDryZoneEntity, ButtonEntity):
    """One-tap button to start a drying session in this zone."""

    _attr_translation_key = "start_drying"
    _attr_icon = "mdi:play-circle-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "start_drying")

    async def async_press(self) -> None:
        """Start drying using the zone's currently selected load type."""
        await self.coordinator.async_start_drying(self._zone_id)


class AirDryLoadButton(AirDryZoneEntity, ButtonEntity):
    """One-tap button about the load in this zone that is the most advanced."""

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.session_active


class AirDryMarkDryButton(AirDryLoadButton):
    """Close a load because it's dry, and learn from how long that took."""

    _attr_translation_key = "mark_dry"
    _attr_icon = "mdi:check-circle-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "mark_dry")

    async def async_press(self) -> None:
        """Close the load."""
        await self.coordinator.async_finish_drying(self._zone_id, feedback=FEEDBACK_JUST_RIGHT)


class AirDryStillDampButton(AirDryLoadButton):
    """Keep a load that should be dry by now open, and learn that it takes longer."""

    _attr_translation_key = "still_damp"
    _attr_icon = "mdi:water-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "still_damp")

    async def async_press(self) -> None:
        """Correct the estimate for the load."""
        await self.coordinator.async_keep_drying(self._zone_id)
