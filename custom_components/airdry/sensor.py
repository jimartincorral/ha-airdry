"""Sensor platform for AirDry."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPressure, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AirDryConfigEntry
from .const import ALL_ADVICE_CODES, ZONE_STATUSES
from .coordinator import AirDryCoordinator
from .entity import AirDryHubEntity, AirDryZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirDryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AirDry hub and zone sensors."""
    coordinator = entry.runtime_data

    async_add_entities(
        [
            AirDryBestZoneSensor(coordinator),
            AirDryActiveSessionsSensor(coordinator),
            AirDryBestTimeSensor(coordinator),
        ]
    )

    if not coordinator.data:
        return

    for zone_id in coordinator.data.zones:
        async_add_entities(
            [
                AirDryZoneStatusSensor(coordinator, zone_id),
                AirDryZoneEstimateSensor(coordinator, zone_id),
                AirDryZoneTimeRemainingSensor(coordinator, zone_id),
                AirDryZoneEstimatedReadySensor(coordinator, zone_id),
                AirDryZoneProgressSensor(coordinator, zone_id),
                AirDryZonePrimaryAdviceSensor(coordinator, zone_id),
                AirDryZoneVpdSensor(coordinator, zone_id),
                AirDryZoneAbsoluteHumiditySensor(coordinator, zone_id),
                AirDryZoneAccuracySensor(coordinator, zone_id),
            ],
            config_subentry_id=zone_id,
        )


class AirDryBestZoneSensor(AirDryHubEntity, SensorEntity):
    """Best drying zone right now."""

    _attr_translation_key = "best_drying_zone"
    _attr_icon = "mdi:tshirt-crew-outline"
    _unrecorded_attributes = frozenset({"zones"})

    def __init__(self, coordinator: AirDryCoordinator) -> None:
        super().__init__(coordinator, "best_drying_zone")

    @property
    def native_value(self) -> str | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.best_zone_name

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self.coordinator.data:
            return {}
        return {
            "best_zone_id": self.coordinator.data.best_zone_id,
            "zones": [
                {
                    "zone_id": z.spec.zone_id,
                    "name": z.spec.name,
                    "zone_type": z.spec.zone_type,
                    "status": z.status,
                    "available": z.available,
                    "estimate_normal_hours": z.estimate_normal_hours if z.available else None,
                    "estimate_normal_boost_hours": (
                        z.estimate_normal_boost_hours if z.available else None
                    ),
                    "rain_risk": z.advice.rain_risk if z.available else None,
                    "primary_advice": z.advice.primary_code if z.available else None,
                }
                for z in self.coordinator.data.zones.values()
            ],
        }


class AirDryBestTimeSensor(AirDryHubEntity, SensorEntity):
    """When to hang the next load for it to dry fast. The attributes have the zone."""

    _attr_translation_key = "best_time_to_hang"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:calendar-clock"
    _unrecorded_attributes = frozenset({"zones"})

    def __init__(self, coordinator: AirDryCoordinator) -> None:
        super().__init__(coordinator, "best_time_to_hang")

    @property
    def native_value(self) -> datetime | None:
        data = self.coordinator.data
        # While now is best, keep the time since when, instead of changing all the time
        return data.good_to_hang_since or (data.best_start.start if data.best_start else None)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        best = data.best_start
        return {
            "zone_id": best.zone_id if best else None,
            "zone_name": best.zone_name if best else None,
            "drying_hours": round(best.drying_hours, 1) if best else None,
            "drying_hours_now": (
                round(data.drying_hours_now, 1) if data.drying_hours_now is not None else None
            ),
            "estimated_ready": best.estimated_ready.isoformat() if best else None,
            "zones": [
                zone.best_start.as_dict() for zone in data.zones.values() if zone.best_start
            ],
        }


class AirDryActiveSessionsSensor(AirDryHubEntity, SensorEntity):
    """Number of active drying sessions across all zones."""

    _attr_translation_key = "active_sessions"
    _attr_icon = "mdi:washing-machine"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"sessions"})

    def __init__(self, coordinator: AirDryCoordinator) -> None:
        super().__init__(coordinator, "active_sessions")

    @property
    def native_value(self) -> int:
        if not self.coordinator.data:
            return 0
        return self.coordinator.data.active_sessions_count

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self.coordinator.data:
            return {"sessions": []}
        return {
            "sessions": [s.as_dict() for s in self.coordinator.data.sessions],
        }


class AirDryZoneStatusSensor(AirDryZoneEntity, SensorEntity):
    """Current status of a drying zone."""

    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(ZONE_STATUSES)
    _attr_icon = "mdi:tshirt-crew"
    _unrecorded_attributes = frozenset({"sessions"})

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "status")

    @property
    def native_value(self) -> str | None:
        zone = self.zone_data
        return zone.status if zone else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        if not zone:
            return {}
        return {
            "active_loads_count": zone.active_loads_count,
            "sessions": [s.as_dict() for s in zone.sessions],
        }


class AirDryZoneEstimateSensor(AirDryZoneEntity, SensorEntity):
    """Estimated drying time for a fresh normal load right now."""

    _attr_translation_key = "drying_time_estimate"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:timer-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "drying_time_estimate")

    @property
    def available(self) -> bool:
        """Return True if coordinator, zone snapshot, and required sensors are ready."""
        zone = self.zone_data
        return super().available and zone is not None and zone.available

    @property
    def native_value(self) -> float | None:
        zone = self.zone_data
        return zone.estimate_normal_hours if zone else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        if not zone:
            return {}
        return {"estimate_boost_hours": zone.estimate_normal_boost_hours}


class AirDryZoneTimeRemainingSensor(AirDryZoneEntity, SensorEntity):
    """Remaining drying time for the active session in this zone."""

    _attr_translation_key = "time_remaining"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:timer-sand"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "time_remaining")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return (
            super().available
            and zone is not None
            and zone.available
            and zone.session_active
        )

    @property
    def native_value(self) -> float | None:
        zone = self.zone_data
        return zone.time_remaining_hours if zone else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        if not zone:
            return {}
        return {
            "time_remaining_boost_hours": zone.time_remaining_boost_hours,
            "estimated_ready_boost": (
                zone.estimated_ready_boost.isoformat() if zone.estimated_ready_boost else None
            ),
        }


class AirDryZoneEstimatedReadySensor(AirDryZoneEntity, SensorEntity):
    """Estimated completion timestamp for the active session."""

    _attr_translation_key = "estimated_ready"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:clock-check-outline"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "estimated_ready")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return (
            super().available
            and zone is not None
            and zone.available
            and zone.session_active
            and zone.progress_pct < 100.0
            and zone.estimated_ready is not None
        )

    @property
    def native_value(self) -> datetime | None:
        zone = self.zone_data
        return zone.estimated_ready if zone else None


class AirDryZoneProgressSensor(AirDryZoneEntity, SensorEntity):
    """Accumulated drying progress percentage for the active session."""

    _attr_translation_key = "drying_progress"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:progress-clock"
    _unrecorded_attributes = frozenset({"sessions"})

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "drying_progress")

    @property
    def native_value(self) -> float | None:
        zone = self.zone_data
        return zone.progress_pct if zone else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        if not zone:
            return {}
        return {
            "active_loads_count": zone.active_loads_count,
            "sessions": [s.as_dict() for s in zone.sessions],
        }


class AirDryZonePrimaryAdviceSensor(AirDryZoneEntity, SensorEntity):
    """Primary structured drying advice with rich diagnostic attributes."""

    _attr_translation_key = "primary_advice"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(ALL_ADVICE_CODES)
    _attr_icon = "mdi:lightbulb-on-outline"
    _unrecorded_attributes = frozenset({"advice_items", "actionable_suggestions"})

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "primary_advice")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.available

    @property
    def native_value(self) -> str | None:
        zone = self.zone_data
        return zone.advice.primary_code if zone else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        if not zone:
            return {}
        return {
            "advice_codes": [item.code for item in zone.advice.items],
            "advice_items": [
                {"code": item.code, "severity": item.severity, "params": item.params}
                for item in zone.advice.items
            ],
            "actionable_suggestions": [
                rec.as_dict() for rec in zone.advice.recommended_actions
            ],
            "vpd_kpa": round(zone.psychrometrics.vpd_kpa, 2),
            "wet_bulb_c": round(zone.psychrometrics.wet_bulb_c, 1),
            "wet_bulb_depression_c": round(zone.psychrometrics.wet_bulb_depression_c, 1),
            "absolute_humidity_gm3": round(zone.psychrometrics.absolute_humidity_gm3, 1),
            "outdoor_ah_gm3": zone.outdoor_ah_gm3,
            "delta_ah_gm3": zone.delta_ah_gm3,
            "dew_point_c": round(zone.psychrometrics.dew_point_c, 1),
            "rain_expected_at": (
                zone.rain_expected_at.isoformat() if zone.rain_expected_at else None
            ),
            "rain_probability": zone.rain_probability,
            "max_wind_gust_kmh": zone.max_wind_gust_kmh,
            "exceeds_48h": zone.exceeds_48h,
            "rate_pct_h": zone.rate_pct_h,
            "calibration_factor": zone.effective_calibration_factor,
            "manual_calibration_factor": zone.manual_calibration_factor,
            "auto_calibration_factor": zone.auto_calibration_factor,
            "auto_calibration_samples": zone.auto_calibration_samples,
        }


class AirDryZoneVpdSensor(AirDryZoneEntity, SensorEntity):
    """Vapor pressure deficit diagnostic sensor."""

    _attr_translation_key = "vpd"
    _attr_device_class = SensorDeviceClass.PRESSURE
    _attr_native_unit_of_measurement = UnitOfPressure.KPA
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:water-percent"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "vpd")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.available

    @property
    def native_value(self) -> float | None:
        zone = self.zone_data
        return round(zone.psychrometrics.vpd_kpa, 2) if zone else None


class AirDryZoneAbsoluteHumiditySensor(AirDryZoneEntity, SensorEntity):
    """Absolute humidity diagnostic sensor (g/m³)."""

    _attr_translation_key = "absolute_humidity"
    _attr_native_unit_of_measurement = "g/m³"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:water"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "absolute_humidity")

    @property
    def available(self) -> bool:
        zone = self.zone_data
        return super().available and zone is not None and zone.available

    @property
    def native_value(self) -> float | None:
        zone = self.zone_data
        return round(zone.psychrometrics.absolute_humidity_gm3, 1) if zone else None


class AirDryZoneAccuracySensor(AirDryZoneEntity, SensorEntity):
    """How right the estimates for the latest loads were, from what users said about them."""

    _attr_translation_key = "estimate_accuracy"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:bullseye-arrow"

    def __init__(self, coordinator: AirDryCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "estimate_accuracy")

    @property
    def native_value(self) -> int | None:
        zone = self.zone_data
        return zone.accuracy.accuracy_pct if zone and zone.accuracy else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone_data
        if not zone or not zone.accuracy:
            return {}
        attributes = zone.accuracy.as_dict()
        del attributes["accuracy_pct"]
        return attributes
