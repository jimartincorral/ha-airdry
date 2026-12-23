"""Binary sensor platform for AirDry."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .const import OUTDOOR_ZONE_TYPES, ZONE_TYPE_INDOOR
from .coordinator import AirDryCoordinator
from .entity import AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AirDry binary sensors per zone."""
    coordinator = entry.runtime_data
    if not coordinator.data:
        return

    for zone_id, zone in coordinator.data.zones.items():
        entities: list[BinarySensorEntity] = [AirDryDryingActiveBinarySensor(coordinator, zone_id)]
        if zone.spec.zone_type in OUTDOOR_ZONE_TYPES:
            entities.append(AirDryRainRiskBinarySensor(coordinator, zone_id))
        if zone.spec.zone_type == ZONE_TYPE_INDOOR:
            entities.append(AirDryMoldRiskBinarySensor(coordinator, zone_id))
        async_add_entities(entities, config_subentry_id=zone_id)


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
