"""Binary sensor platform for AirDry."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .const import OUTDOOR_ZONE_TYPES, ZONE_TYPE_INDOOR
from .coordinator import AirDryCoordinator
from .entity import AirDryHubEntity, AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AirDry hub and zone binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities([AirDryGoodTimeBinarySensor(coordinator)])
    if not coordinator.data:
        return

    for zone_id, zone in coordinator.data.zones.items():
        entities: list[BinarySensorEntity] = [AirDryDryingActiveBinarySensor(coordinator, zone_id)]
        if zone.spec.zone_type in OUTDOOR_ZONE_TYPES:
            entities.append(AirDryRainRiskBinarySensor(coordinator, zone_id))
        if zone.spec.zone_type == ZONE_TYPE_INDOOR:
            entities.append(AirDryMoldRiskBinarySensor(coordinator, zone_id))
            entities.append(AirDrySeemsDryBinarySensor(coordinator, zone_id))
        async_add_entities(entities, config_subentry_id=zone_id)


class AirDryGoodTimeBinarySensor(AirDryHubEntity, BinarySensorEntity):
    """On while waiting wouldn't make the next load dry much faster."""

    _attr_translation_key = "good_time_to_hang"
    _attr_icon = "mdi:hanger"

    def __init__(self, coordinator: AirDryCoordinator) -> None:
        super().__init__(coordinator, "good_time_to_hang")

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return super().available and any(zone.available for zone in data.zones.values())

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.good_to_hang_since is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        best = self.coordinator.data.best_start
        return {"zone_name": best.zone_name if best else None}


class AirDryDryingActiveBinarySensor(AirDryZoneEntity, BinarySensorEntity):
    """On while a drying session is active in this zone."""

    _attr_translation_key = "drying_active"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "drying_active")

    @property
    def is_on(self) -> bool:
        zone = self.zone_data
        return bool(zone and zone.session_active)


class AirDryRainRiskBinarySensor(AirDryZoneEntity, BinarySensorEntity):
    """On if rain is occurring or expected before outdoor drying finishes."""

    _attr_translation_key = "rain_risk"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "rain_risk")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.available

    @property
    def is_on(self) -> bool:
        zone = self.zone_data
        return bool(zone and zone.advice.rain_risk)


class AirDryMoldRiskBinarySensor(AirDryZoneEntity, BinarySensorEntity):
    """On if indoor relative humidity exceeds the configured mold risk threshold."""

    _attr_translation_key = "mold_risk"
    _attr_device_class = BinarySensorDeviceClass.MOISTURE

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "mold_risk")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.available

    @property
    def is_on(self) -> bool:
        zone = self.zone_data
        return bool(zone and zone.advice.mold_risk)


class AirDrySeemsDryBinarySensor(AirDryZoneEntity, BinarySensorEntity):
    """On once laundry no longer makes the room humid. Unknown if that can't be told."""

    _attr_translation_key = "seems_dry"
    _attr_icon = "mdi:tshirt-crew-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "seems_dry")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.available and zone.session_active

    @property
    def is_on(self) -> bool | None:
        zone = self.zone_data
        return zone.humidity_watch.seems_dry if zone and zone.humidity_watch else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        watch = zone.humidity_watch if zone else None
        if watch is None:
            return {}
        added = watch.added_gm3
        return {
            "added_humidity_gm3": round(added, 1) if added is not None else None,
            "highest_added_humidity_gm3": round(watch.peak_gm3, 1),
        }
