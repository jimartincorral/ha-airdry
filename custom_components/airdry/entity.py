"""Base entity classes for AirDry."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL_HUB, MODEL_ZONE
from .coordinator import AirDryCoordinator, ZoneRuntimeData


def zone_unique_id(entry_id: str, zone_id: str, key: str) -> str:
    """Return the unique ID of a zone entity."""
    return f"{entry_id}_{zone_id}_{key}"


def zone_identifier(entry_id: str, zone_id: str) -> tuple[str, str]:
    """Return the device identifier of a zone."""
    return (DOMAIN, f"{entry_id}_{zone_id}")


class AirDryHubEntity(CoordinatorEntity[AirDryCoordinator]):
    """Base class for hub-level AirDry entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AirDryCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_hub_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name=coordinator.entry.title,
            manufacturer=MANUFACTURER,
            model=MODEL_HUB,
            entry_type=DeviceEntryType.SERVICE,
        )


class AirDryZoneEntity(CoordinatorEntity[AirDryCoordinator]):
    """Base class for zone-level AirDry entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AirDryCoordinator,
        zone_id: str,
        key: str,
    ) -> None:
        super().__init__(coordinator)
        self._zone_id = zone_id
        self._attr_unique_id = zone_unique_id(coordinator.entry.entry_id, zone_id, key)
        subentry = coordinator.entry.subentries[zone_id]
        area_name = coordinator.data.zones[zone_id].suggested_area if coordinator.data else None
        self._attr_device_info = DeviceInfo(
            identifiers={zone_identifier(coordinator.entry.entry_id, zone_id)},
            name=subentry.title,
            manufacturer=MANUFACTURER,
            model=MODEL_ZONE,
            entry_type=DeviceEntryType.SERVICE,
            suggested_area=area_name,
        )

    @property
    def zone_data(self) -> ZoneRuntimeData | None:
        """Return the latest runtime snapshot for this zone."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.zones.get(self._zone_id)

    @property
    def available(self) -> bool:
        """Return True if coordinator and zone snapshot exist."""
        return super().available and self.zone_data is not None
