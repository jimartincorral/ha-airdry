"""DataUpdateCoordinator and runtime orchestration for AirDry."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4

from astral import Observer
from astral.sun import elevation
from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .accuracy import Accuracy, estimate_error_hours, zone_accuracy
from .advisor import (
    AdviceResult,
    RecommendedAction,
    evaluate_indoor_advice,
    evaluate_outdoor_advice,
)
from .const import (
    ACTION_MANUAL_BOOST_ON,
    CONF_AC_ENTITY,
    CONF_AREA_ID,
    CONF_AUTO_CALIBRATION,
    CONF_CALIBRATION_FACTOR,
    CONF_DEFAULT_LOAD_TYPE,
    CONF_DEFAULT_SPIN_SPEED,
    CONF_DEHUMIDIFIER_ENTITY,
    CONF_FALLBACK_WEATHER_ENTITY,
    CONF_FAN_ENTITIES,
    CONF_HAS_MANUAL_BOOST,
    CONF_HEATER_ENTITIES,
    CONF_HEATING_SCHEDULE_ENTITY,
    CONF_HUMIDITY_SENSOR,
    CONF_MOLD_RH_THRESHOLD,
    CONF_OUTDOOR_HUMIDITY_SENSOR,
    CONF_OUTDOOR_TEMP_SENSOR,
    CONF_RAIN_PROB_THRESHOLD,
    CONF_ROOM_SIZE,
    CONF_SUN_EXPOSURE,
    CONF_TEMP_SENSOR,
    CONF_UPDATE_INTERVAL,
    CONF_WEATHER_ENTITY,
    CONF_WIND_EXPOSURE,
    CONF_WIND_GUST_THRESHOLD,
    CONF_WINDOW_SENSORS,
    CONF_ZONE_TYPE,
    DEBOUNCE_MAX_WAIT_SECONDS,
    DEBOUNCE_SECONDS,
    DEFAULT_AUTO_CALIBRATION,
    DEFAULT_CALIBRATION_FACTOR,
    DEFAULT_MOLD_RH_THRESHOLD,
    DEFAULT_RAIN_PROB_THRESHOLD,
    DEFAULT_ROOM_SIZE_M2,
    DEFAULT_SPIN_SPEED,
    DEFAULT_UPDATE_INTERVAL,
    DEFAULT_WIND_GUST_THRESHOLD,
    DOMAIN,
    EVENT_ADVICE_CHANGED,
    EVENT_ESTIMATED_DRY,
    EVENT_GOOD_TIME_TO_HANG,
    EVENT_RAIN_ALERT,
    EVENT_SEEMS_DRY,
    EVENT_SESSION_FINISHED,
    EVENT_SESSION_STARTED,
    FEEDBACK_NONE,
    FEEDBACK_STILL_DAMP,
    FORECAST_CACHE_TTL_MINUTES,
    FORECAST_MAX_AGE_HOURS,
    GOOD_TIME_REARM_MINUTES,
    HANG_FROM_HOUR,
    HANG_UNTIL_HOUR,
    LOAD_NORMAL,
    LOAD_SIZE_MEDIUM,
    LOAD_SIZES,
    LOAD_TYPES,
    MAX_AUTO_CALIBRATION_FACTOR,
    MAX_CALIBRATION_FACTOR,
    MAX_DELTA_MINUTES,
    MAX_ESTIMATE_HOURS,
    MAX_SESSIONS_PER_ZONE,
    MAX_SIMULATION_HOURS,
    MIN_AUTO_CALIBRATION_FACTOR,
    MIN_EFFECTIVE_CALIBRATION_FACTOR,
    OUTDOOR_ZONE_TYPES,
    PASSIVE_SAVE_INTERVAL_MINUTES,
    RAIN_ALERT_REARM_MINUTES,
    RAIN_CONDITIONS,
    SENSOR_HOLD_MINUTES,
    STARTUP_SENSOR_GRACE_SECONDS,
    STATUS_DRY,
    STATUS_DRYING,
    STATUS_IDLE,
    STATUS_RAIN_ALERT,
    SUBENTRY_TYPE_ZONE,
    SUN_FULL,
    WIND_EXPOSED,
    ZONE_TYPE_INDOOR,
    ZONE_TYPE_OUTDOOR,
)
from .devices import (
    active_ac_mode,
    async_run_action,
    first_available,
    heating_mode,
    supports_mode,
)
from .dryness import HumidityWatch
from .errors import action_error, input_error
from .issues import async_check_entities, async_check_weather
from .physics import (
    TOTAL_EFFECTIVE_UNITS,
    HourlyForecastPoint,
    IndoorConditions,
    Load,
    MoveAlternative,
    OutdoorConditions,
    OutdoorSimulationResult,
    Psychrometrics,
    ScheduleSlot,
    SessionState,
    StartOption,
    WeeklyScheduleBlocks,
    ZoneSpec,
    advance_session,
    build_indoor_schedule_from_conditions,
    build_outdoor_schedule,
    choose_start,
    clamp,
    compute_calibration_update,
    compute_indoor_rate,
    compute_move_alternative_indoor,
    compute_move_alternative_outdoor,
    compute_psychrometrics,
    correct_load,
    estimate_indoor_schedule_hours,
    find_start_options,
    hourly_forecast,
    hourly_slots,
    load_factor_for,
    ready_at,
    remaining_effective_units,
    schedule_slowdown,
    set_back_damp_load,
    simulate_outdoor_drying,
    sun_strength,
    upcoming_forecast,
)
from .storage import AirDryHistory, AirDryStore
from .units import climate_to_celsius, sensor_value, weather_value

_LOGGER = logging.getLogger(__name__)


# Payload fields derived from readings, reported as None while a zone has none
_READING_FIELDS: tuple[str, ...] = (
    "estimate_normal_hours",
    "estimate_normal_boost_hours",
    "time_remaining_hours",
    "time_remaining_boost_hours",
    "estimated_ready",
    "estimated_ready_boost",
    "temperature_c",
    "humidity_pct",
    "vpd_kpa",
    "wet_bulb_c",
    "wet_bulb_depression_c",
    "absolute_humidity_gm3",
    "outdoor_ah_gm3",
    "delta_ah_gm3",
    "dew_point_c",
    "primary_advice",
    "rain_risk",
    "mold_risk",
    "max_wind_gust_kmh",
    "exceeds_48h",
)


def _without_advice(advice: AdviceResult) -> AdviceResult:
    """Strip advice that was evaluated on placeholder readings."""
    return replace(advice, items=[], recommended_actions=[], mold_risk=False, rain_risk=False)


def _first_not_none(*values: float | None) -> float | None:
    """Return the first value that is not None (preserving 0.0)."""
    for value in values:
        if value is not None:
            return value
    return None


@dataclass(slots=True)
class SessionRuntimeData:
    """Computed live snapshot for a single active drying load."""

    session_id: str
    zone_id: str
    zone_name: str
    label: str | None
    load_type: str
    load_size: str
    spin_speed: int
    model: Load
    status: str
    started_at: datetime
    progress_pct: float
    delivered_units: float
    time_remaining_hours: float
    estimated_ready: datetime | None
    move_alternatives: list[MoveAlternative] = field(default_factory=list)
    time_remaining_boost_hours: float | None = None
    estimated_ready_boost: datetime | None = None
    available: bool = True

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "session_id": self.session_id,
            "zone_id": self.zone_id,
            "zone_name": self.zone_name,
            "label": self.label,
            "load_type": self.load_type,
            "load_size": self.load_size,
            "spin_speed": self.spin_speed,
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "progress_pct": round(self.progress_pct, 1),
            "delivered_units": round(self.delivered_units, 1),
            "time_remaining_hours": round(self.time_remaining_hours, 1),
            "estimated_ready": self.estimated_ready.isoformat() if self.estimated_ready else None,
            "time_remaining_boost_hours": (
                round(self.time_remaining_boost_hours, 1)
                if self.time_remaining_boost_hours is not None
                else None
            ),
            "estimated_ready_boost": (
                self.estimated_ready_boost.isoformat()
                if self.estimated_ready_boost
                else None
            ),
            "move_alternatives": [alt.as_dict() for alt in self.move_alternatives],
        }
        if not self.available:
            payload.update({key: None for key in _READING_FIELDS if key in payload})
        return payload


@dataclass(slots=True, kw_only=True)
class ZoneRuntimeData:
    """Computed live snapshot for a single drying zone."""

    spec: ZoneSpec
    subentry: ConfigSubentry
    suggested_area: str | None
    available: bool
    status: str
    load_type: str
    next_load_type: str
    next_load_size: str
    session_active: bool
    active_loads_count: int
    sessions: list[SessionRuntimeData]
    started_at: datetime | None
    progress_pct: float
    estimate_normal_hours: float
    time_remaining_hours: float | None
    time_remaining_boost_hours: float | None
    estimated_ready: datetime | None
    estimated_ready_boost: datetime | None
    psychrometrics: Psychrometrics
    outdoor_ah_gm3: float | None
    delta_ah_gm3: float | None
    advice: AdviceResult
    rate_pct_h: float
    manual_calibration_factor: float
    auto_calibration_factor: float
    auto_calibration_samples: int
    effective_calibration_factor: float
    accuracy: Accuracy | None
    best_start: StartOption | None = None
    # Outdoor zones
    rain_expected_at: datetime | None = None
    rain_probability: int = 0
    max_wind_gust_kmh: float | None = None
    exceeds_48h: bool = False
    # Indoor zones
    estimate_normal_boost_hours: float | None = None
    manual_boost: bool = False
    has_manual_boost: bool = False
    humidity_watch: HumidityWatch | None = None  # While it has loads


@dataclass(slots=True)
class AirDryData:
    """Coordinator snapshot for the entire AirDry hub."""

    zones: dict[str, ZoneRuntimeData]
    best_zone_id: str | None
    best_zone_name: str | None
    active_sessions_count: int
    sessions: list[SessionRuntimeData]
    outdoor_conditions: OutdoorConditions
    best_start: StartOption | None
    drying_hours_now: float | None  # In the best zone to hang a load now
    good_to_hang_since: datetime | None  # None if waiting is better


@dataclass(slots=True, kw_only=True)
class _Update:
    """What the zones need during one update, and what they change."""

    now: datetime
    forecast: list[HourlyForecastPoint]
    outdoor: OutdoorConditions
    outdoor_available: bool
    next_sunset: datetime | None
    heating_on: bool
    heating_next_event: datetime | None
    heating_weekly_blocks: WeeklyScheduleBlocks | None
    rain_threshold: int
    waiting_for_weather: bool
    waiting: bool  # For the weather or any sensor to start up
    progress_changed: bool = False
    sessions_changed: bool = False
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


@dataclass(slots=True, kw_only=True)
class _OutdoorZone:
    """An outdoor zone, with what is needed to compare it to others."""

    data: ZoneRuntimeData
    conditions: OutdoorConditions
    normal_hours: float
    rain: bool


@dataclass(slots=True, kw_only=True)
class _IndoorZone:
    """An indoor zone, with what is needed to compare it to others."""

    data: ZoneRuntimeData
    conditions: IndoorConditions
    normal_hours: float
    rate_pct_h: float
    schedule: list[ScheduleSlot]
    boosted: IndoorConditions | None
    loads: list[Load]


def zone_identifier(entry_id: str, zone_id: str) -> tuple[str, str]:
    """Return the device identifier of a zone."""
    return (DOMAIN, f"{entry_id}_{zone_id}")


def unknown_zone_error(hass: HomeAssistant, zone_ref: str) -> ServiceValidationError:
    """Return the error for a zone that isn't there, named as the user knows it."""
    device = dr.async_get(hass).async_get(zone_ref.strip())
    return input_error("unknown_zone", zone=(device and device.name) or zone_ref)


def _manual_calibration(sub: ConfigSubentry) -> float:
    return float(sub.data.get(CONF_CALIBRATION_FACTOR, DEFAULT_CALIBRATION_FACTOR))


def _load_data(
    spec: ZoneSpec,
    session: SessionState,
    now: datetime,
    hours: float,
    *,
    available: bool,
    rain_alert: bool = False,
    boost_hours: float | None = None,
) -> SessionRuntimeData:
    """Return the snapshot of a load that needs the given hours to dry."""
    if rain_alert:
        status = STATUS_RAIN_ALERT
    else:
        status = STATUS_DRY if session.progress_pct >= 100.0 else STATUS_DRYING
    return SessionRuntimeData(
        session_id=session.session_id,
        zone_id=spec.zone_id,
        zone_name=spec.name,
        label=session.label,
        load_type=session.load_type,
        load_size=session.load_size,
        spin_speed=session.spin_speed,
        model=session.load,
        status=status,
        started_at=session.started_at,
        progress_pct=round(session.progress_pct, 1),
        delivered_units=round(session.delivered_units, 1),
        time_remaining_hours=round(hours, 1),
        estimated_ready=ready_at(now, hours) if session.progress_pct < 100.0 else None,
        time_remaining_boost_hours=round(boost_hours, 1) if boost_hours is not None else None,
        estimated_ready_boost=ready_at(now, boost_hours) if boost_hours is not None else None,
        available=available,
    )


def _elapsed_hours(session: SessionState, now: datetime) -> float:
    return round(max(0.0, (now - session.started_at).total_seconds() / 3600.0), 2)


def _note_first_estimate(
    session: SessionState,
    now: datetime,
    hours: float,
    spec: ZoneSpec,
    psychrometrics: Psychrometrics,
) -> None:
    """Remember the first estimate for a load, to compare it later with how long it took."""
    if session.first_estimate is None and 0.0 < hours < MAX_ESTIMATE_HOURS:
        session.first_estimate = {
            "estimated_hours": round(_elapsed_hours(session, now) + hours, 1),
            "temperature_c": round(psychrometrics.temp_c, 1),
            "humidity_pct": round(psychrometrics.rh_pct, 1),
            "calibration_factor": round(spec.calibration_factor, 3),
        }


def _all_ready_at(sessions: list[SessionRuntimeData]) -> datetime | None:
    """Return when every load still drying will be dry, or None if that's unknown."""
    ready = [s.estimated_ready for s in sessions if s.progress_pct < 100.0]
    if not ready or None in ready:
        return None
    return max(ready)


def select_best_zone(zones: Iterable[ZoneRuntimeData]) -> ZoneRuntimeData | None:
    """Return the fastest zone with readings, preferring ones without rain risk."""
    return min(
        (zone for zone in zones if zone.available),
        key=lambda zone: (zone.advice.rain_risk, zone.estimate_normal_hours),
        default=None,
    )


class AirDryCoordinator(DataUpdateCoordinator[AirDryData]):
    """Coordinate sensor reads, weather forecasts, multi-load sessions, and advice."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.store = AirDryStore(hass, entry.entry_id)
        self.history = AirDryHistory(hass, entry.entry_id)
        interval_min = int(self._option(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(minutes=max(1, interval_min)),
        )
        self._unsub_listeners: list[Callable[[], None]] = []
        self._unsub_debounce: Callable[[], None] | None = None
        self._debounce_deadline: float | None = None
        self._unsub_startup_retry: Callable[[], None] | None = None
        self._started_at: datetime = dt_util.utcnow()
        self._last_sensor_values: dict[str, tuple[datetime, float]] = {}
        self._forecast_cache: dict[str, tuple[datetime, list[HourlyForecastPoint]]] = {}
        self._schedule_cache: dict[str, tuple[datetime, WeeklyScheduleBlocks]] = {}
        self._force_forecast_refresh: bool = False
        self._missing_since: dict[str, datetime] = {}
        self._last_passive_save: datetime | None = None
        self._update_lock = asyncio.Lock()
        # Per zone with readings: drying rate, and whether loads are getting wet
        self._zone_rates: dict[str, tuple[float, bool]] = {}
        self._good_to_hang_since: datetime | None = None
        self._better_later_since: datetime | None = None
        # Whether to announce the next good time. Not known before the first update
        self._announce_good_time: bool | None = None

    def _option(self, key: str, default: Any) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    def _zone_subentries(self) -> list[ConfigSubentry]:
        return [
            sub
            for sub in self.entry.subentries.values()
            if sub.subentry_type == SUBENTRY_TYPE_ZONE
        ]

    def _auto_calibration_info(self, zone_id: str) -> tuple[float, int]:
        raw = self.store.auto_calibration.get(zone_id)
        if not isinstance(raw, dict):
            return 1.0, 0
        factor = clamp(
            float(raw.get("factor", 1.0)),
            MIN_AUTO_CALIBRATION_FACTOR,
            MAX_AUTO_CALIBRATION_FACTOR,
        )
        samples = max(0, int(raw.get("samples", 0)))
        return factor, samples

    def _tracked_entities(self) -> dict[str, list[str]]:
        """Return the entities AirDry reads or controls, and the names of what uses them."""
        used_by: dict[str, list[str]] = {}

        def _add(name: str, data: Mapping[str, Any], *keys: str) -> None:
            for key in keys:
                value = data.get(key) or []
                for entity_id in [value] if isinstance(value, str) else value:
                    names = used_by.setdefault(entity_id, [])
                    if name not in names:
                        names.append(name)

        _add(
            self.entry.title,
            self.entry.data,
            CONF_WEATHER_ENTITY,
            CONF_FALLBACK_WEATHER_ENTITY,
            CONF_OUTDOOR_TEMP_SENSOR,
            CONF_OUTDOOR_HUMIDITY_SENSOR,
            CONF_HEATING_SCHEDULE_ENTITY,
        )
        for sub in self._zone_subentries():
            _add(
                sub.title,
                sub.data,
                CONF_TEMP_SENSOR,
                CONF_HUMIDITY_SENSOR,
                CONF_AC_ENTITY,
                CONF_DEHUMIDIFIER_ENTITY,
                CONF_WINDOW_SENSORS,
                CONF_HEATER_ENTITIES,
                CONF_FAN_ENTITIES,
            )
        return used_by

    async def async_initialize(self) -> None:
        """Load persisted store data and attach state listeners."""
        await self.store.async_load()
        await self.history.async_load()
        zones = self._zone_subentries()
        if self.store.prune_unknown_zones(
            {sub.subentry_id for sub in zones},
            {sub.subentry_id for sub in zones if sub.data.get(CONF_HAS_MANUAL_BOOST)},
        ):
            await self.store.async_save()
        self._register_listeners()

    def _register_listeners(self) -> None:
        self.async_shutdown_listeners()
        entity_ids = sorted(self._tracked_entities())
        if not entity_ids:
            return
        self._unsub_listeners.append(
            async_track_state_change_event(self.hass, entity_ids, self._handle_state_event)
        )

    @callback
    def _handle_state_event(self, _event: Event) -> None:
        # Wait until the sensors are quiet, but not forever: some never are
        now = monotonic()
        if self._unsub_debounce is not None:
            self._unsub_debounce()
        if self._debounce_deadline is None:
            self._debounce_deadline = now + DEBOUNCE_MAX_WAIT_SECONDS
        self._unsub_debounce = async_call_later(
            self.hass,
            clamp(self._debounce_deadline - now, 0.0, DEBOUNCE_SECONDS),
            self._async_debounced_refresh,
        )

    @callback
    def _async_debounced_refresh(self, _now: datetime) -> None:
        self._unsub_debounce = None
        self._debounce_deadline = None
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def async_shutdown_listeners(self) -> None:
        """Unsubscribe all state-change and debounce listeners."""
        if self._unsub_debounce is not None:
            self._unsub_debounce()
            self._unsub_debounce = None
            self._debounce_deadline = None
        if self._unsub_startup_retry is not None:
            self._unsub_startup_retry()
            self._unsub_startup_retry = None
        while self._unsub_listeners:
            unsub = self._unsub_listeners.pop()
            unsub()

    @callback
    def _schedule_startup_retry(self) -> None:
        if self._unsub_startup_retry is not None:
            return
        self._unsub_startup_retry = async_call_later(
            self.hass,
            15.0,
            self._async_startup_retry,
        )

    @callback
    def _async_startup_retry(self, _now: datetime) -> None:
        self._unsub_startup_retry = None
        self.hass.async_create_task(self.async_request_refresh())

    def _read_float_cached(
        self, entity_id: str | None, now: datetime
    ) -> tuple[float | None, bool]:
        if not entity_id:
            return None, False
        live = self._read_float(entity_id)
        if live is not None:
            self._last_sensor_values[entity_id] = (now, live)
            return live, False
        cached = self._last_sensor_values.get(entity_id)
        if cached is not None and (now - cached[0]) <= timedelta(minutes=SENSOR_HOLD_MINUTES):
            return cached[1], False
        if (now - self._started_at).total_seconds() < STARTUP_SENSOR_GRACE_SECONDS:
            return None, True
        return None, False

    def _read_float(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            return None
        return sensor_value(state)

    def _read_weather(self, entity_id: str | None, attr: str) -> float | None:
        """Read a current weather value in the model's metric units."""
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        return weather_value(self.hass, state.attributes, state.attributes, attr)

    async def _async_fetch_hourly_forecast(
        self, weather_entity: str | None, now: datetime
    ) -> list[HourlyForecastPoint]:
        if not weather_entity:
            return []

        cached = self._forecast_cache.get(weather_entity)
        if (
            cached is not None
            and not self._force_forecast_refresh
            and (now - cached[0]) < timedelta(minutes=FORECAST_CACHE_TTL_MINUTES)
        ):
            return upcoming_forecast(cached[1], now)

        points = await self._async_request_hourly_forecast(weather_entity, now)
        if points:
            self._forecast_cache[weather_entity] = (now, points)
        elif cached is not None and (now - cached[0]) < timedelta(hours=FORECAST_MAX_AGE_HOURS):
            points = cached[1]
        return upcoming_forecast(points, now)

    async def _async_request_hourly_forecast(
        self, weather_entity: str, now: datetime
    ) -> list[HourlyForecastPoint]:
        """Request a new forecast; return an empty list if there is none."""
        # Home Assistant logs a warning for requests to entities that aren't there,
        # which is usual while it starts
        state = self.hass.states.get(weather_entity)
        if state is None or state.state == STATE_UNAVAILABLE:
            return []
        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": weather_entity, "type": "hourly"},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Failed to fetch forecast for %s: %s", weather_entity, err)
            return []

        if not isinstance(response, dict):
            return []
        raw_list = response.get(weather_entity, {}).get("forecast", [])
        if not isinstance(raw_list, list):
            return []

        points: list[HourlyForecastPoint] = []
        for row in raw_list:
            if not isinstance(row, dict):
                continue
            dt_raw = row.get("datetime")
            dt_obj = dt_util.parse_datetime(str(dt_raw)) if dt_raw else None
            if dt_obj is None:
                continue
            condition = str(row.get("condition") or "")
            point = self._weather_point(state, row, condition, dt_util.as_utc(dt_obj))
            if point is not None:
                points.append(point)
        current = self._weather_point(state, state.attributes, state.state, now)
        return [
            replace(
                point,
                sun=self._sun_strength(
                    point.dt + timedelta(minutes=30),
                    point.condition,
                    point.cloud_coverage_pct,
                    point.uv_index,
                ),
            )
            for point in hourly_forecast(points, now, current)
        ]

    def _weather_point(
        self, weather: State, values: Mapping[str, Any], condition: str, when: datetime
    ) -> HourlyForecastPoint | None:
        """Convert current or forecast weather values, or return None without a temperature."""

        def value(key: str) -> float | None:
            return weather_value(self.hass, weather.attributes, values, key)

        temp_c = value("temperature")
        if temp_c is None:
            return None
        return HourlyForecastPoint(
            dt=when,
            temp_c=temp_c,
            rh_pct=value("humidity"),
            wind_kmh=value("wind_speed") or 0.0,
            wind_gust_kmh=value("wind_gust_speed"),
            uv_index=value("uv_index"),
            cloud_coverage_pct=value("cloud_coverage"),
            condition=condition,
            precipitation_mm=value("precipitation") or 0.0,
            precipitation_probability=value("precipitation_probability") or 0.0,
        )

    def _sun_strength(
        self,
        when: datetime,
        condition: str,
        cloud_coverage_pct: float | None,
        reported_uv: float | None,
    ) -> float:
        home = Observer(self.hass.config.latitude, self.hass.config.longitude)
        return sun_strength(elevation(home, when), condition, cloud_coverage_pct, reported_uv)

    async def _async_fetch_heating_schedule(
        self, schedule_entity: str | None, now: datetime
    ) -> WeeklyScheduleBlocks | None:
        if not schedule_entity or not str(schedule_entity).startswith("schedule."):
            return None

        cached = self._schedule_cache.get(schedule_entity)
        if (
            cached is not None
            and not self._force_forecast_refresh
            and (now - cached[0]) < timedelta(minutes=FORECAST_CACHE_TTL_MINUTES)
        ):
            return cached[1]

        state = self.hass.states.get(schedule_entity)
        if state is None or state.state == STATE_UNAVAILABLE:
            return cached[1] if cached is not None else None
        try:
            response = await self.hass.services.async_call(
                "schedule",
                "get_schedule",
                {"entity_id": schedule_entity},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Failed to fetch schedule %s: %s", schedule_entity, err)
            return cached[1] if cached is not None else None

        if not isinstance(response, dict):
            return cached[1] if cached is not None else None
        raw_sched = response.get(schedule_entity)
        if not isinstance(raw_sched, dict):
            return cached[1] if cached is not None else None

        def _parse_sec(val: Any) -> int | None:
            parts = str(val or "").strip().split(":")
            if len(parts) < 2:
                return None
            try:
                hh = int(parts[0])
                mm = int(parts[1])
                ss = float(parts[2]) if len(parts) >= 3 else 0.0
            except ValueError:
                return None
            # A block until midnight ends at 23:59:59.999999
            return math.ceil(hh * 3600 + mm * 60 + ss)

        parsed: WeeklyScheduleBlocks = {}
        for day, ranges in raw_sched.items():
            if not isinstance(ranges, list):
                continue
            day_blocks: list[tuple[int, int]] = []
            for blk in ranges:
                if not isinstance(blk, dict):
                    continue
                start_s = _parse_sec(blk.get("from"))
                end_s = _parse_sec(blk.get("to"))
                if start_s is not None and end_s is not None and end_s > start_s:
                    day_blocks.append((start_s, end_s))
            parsed[str(day).lower()] = day_blocks

        if parsed:
            self._schedule_cache[schedule_entity] = (now, parsed)
            return parsed
        return cached[1] if cached is not None else None

    def _build_outdoor_conditions(
        self,
        forecast: list[HourlyForecastPoint],
        now: datetime,
        temp_override: str | None = None,
        hum_override: str | None = None,
    ) -> tuple[OutdoorConditions, bool, bool]:
        """Return (conditions, available, waiting for sensors to start up).

        Without a real temperature and humidity the conditions hold placeholders
        that only keep the model running. They must not be published or used to
        advance a load.
        """
        weather_id = self.entry.data.get(CONF_WEATHER_ENTITY)
        fallback_id = self.entry.data.get(CONF_FALLBACK_WEATHER_ENTITY)

        temp_sensor = temp_override or self.entry.data.get(CONF_OUTDOOR_TEMP_SENSOR)
        local_temp, wait_t = self._read_float_cached(temp_sensor, now)
        temp_c = _first_not_none(
            local_temp,
            self._read_weather(weather_id, "temperature"),
            self._read_weather(fallback_id, "temperature"),
        )
        if temp_c is None and forecast:
            temp_c = forecast[0].temp_c

        hum_sensor = hum_override or self.entry.data.get(CONF_OUTDOOR_HUMIDITY_SENSOR)
        local_rh, wait_h = self._read_float_cached(hum_sensor, now)
        rh_pct = _first_not_none(
            local_rh,
            self._read_weather(weather_id, "humidity"),
            self._read_weather(fallback_id, "humidity"),
        )
        if rh_pct is None and forecast:
            rh_pct = forecast[0].rh_pct

        waiting = wait_t or wait_h
        available = temp_c is not None and rh_pct is not None and not waiting
        temp_c = 15.0 if temp_c is None else temp_c
        rh_pct = 60.0 if rh_pct is None else rh_pct

        wind_kmh = _first_not_none(
            self._read_weather(weather_id, "wind_speed"),
            self._read_weather(fallback_id, "wind_speed"),
            forecast[0].wind_kmh if forecast else 5.0,
        )
        if wind_kmh is None:
            wind_kmh = 5.0

        wind_gust_kmh = _first_not_none(
            self._read_weather(weather_id, "wind_gust_speed"),
            self._read_weather(fallback_id, "wind_gust_speed"),
            forecast[0].wind_gust_kmh if forecast else None,
            wind_kmh,
        )
        if wind_gust_kmh is None:
            wind_gust_kmh = wind_kmh

        primary_state = self.hass.states.get(weather_id) if weather_id else None
        fallback_state = self.hass.states.get(fallback_id) if fallback_id else None
        cond_primary = (
            primary_state.state
            if primary_state and primary_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            else ""
        )
        cond_fallback = (
            fallback_state.state
            if fallback_state and fallback_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            else ""
        )
        condition = cond_primary or cond_fallback
        is_raining = condition in RAIN_CONDITIONS

        if forecast and not condition:
            sun = forecast[0].sun
        else:
            weather_used = weather_id if cond_primary else fallback_id
            sun = self._sun_strength(
                now,
                condition,
                self._read_weather(weather_used, "cloud_coverage"),
                self._read_weather(weather_used, "uv_index"),
            )

        return (
            OutdoorConditions(
                temp_c=temp_c,
                rh_pct=clamp(rh_pct, 1.0, 100.0),
                wind_kmh=max(0.0, wind_kmh),
                wind_gust_kmh=max(0.0, wind_gust_kmh),
                sun=sun,
                condition=condition,
                is_raining=is_raining,
            ),
            available,
            waiting,
        )

    def _set_zone_rate(
        self, zone_id: str, available: bool, rate_pct_h: float, getting_wet: bool
    ) -> None:
        if available:
            self._zone_rates[zone_id] = (rate_pct_h, getting_wet)
        else:
            self._zone_rates.pop(zone_id, None)

    def _credit_drying(self, session: SessionState, zone_id: str, now: datetime) -> bool:
        """Count the time since the last credit at the zone's rate; return whether it changed.

        Without readings the time stays open, and counts once they are back.
        """
        if zone_id not in self._zone_rates:
            return False
        rate_pct_h, getting_wet = self._zone_rates[zone_id]
        delta_min = 0.0
        if session.last_tick_at is not None:
            delta_min = clamp(
                (now - session.last_tick_at).total_seconds() / 60.0, 0.0, MAX_DELTA_MINUTES
            )
        session.last_tick_at = now
        if delta_min <= 0.0:
            return False
        advance_session(session, rate_pct_h, delta_min, is_getting_wet=getting_wet)
        return True

    def _next_sunset(self) -> datetime | None:
        sun_state = self.hass.states.get("sun.sun")
        if sun_state is None or sun_state.state != "above_horizon":
            return None
        raw = sun_state.attributes.get("next_setting")
        dt_obj = dt_util.parse_datetime(str(raw)) if raw else None
        return dt_util.as_utc(dt_obj) if dt_obj else None

    def _area_name_for(self, area_id: str | None) -> str | None:
        if not area_id:
            return None
        area_reg = ar.async_get(self.hass)
        entry = area_reg.async_get_area(area_id)
        return entry.name if entry else None

    async def _async_update_data(self) -> AirDryData:
        # Overlapping updates would count the same drying time twice
        async with self._update_lock:
            return await self._async_update_snapshot()

    async def _async_update_snapshot(self) -> AirDryData:
        update = await self._async_start_update()
        indoor_subs: list[ConfigSubentry] = []
        outdoor: dict[str, _OutdoorZone] = {}
        for sub in self._zone_subentries():
            if sub.data.get(CONF_ZONE_TYPE) in OUTDOOR_ZONE_TYPES:
                outdoor[sub.subentry_id] = self._update_outdoor_zone(update, sub)
            else:
                indoor_subs.append(sub)

        # Indoor advice compares against the outdoor zones, so they come first
        best_outdoor = min(
            (zone for zone in outdoor.values() if zone.data.available and not zone.rain),
            key=lambda zone: zone.normal_hours,
            default=None,
        )
        indoor = {
            sub.subentry_id: self._update_indoor_zone(update, sub, best_outdoor)
            for sub in indoor_subs
        }

        await self._async_save_update(update)
        if update.waiting:
            self._schedule_startup_retry()

        zones = {zone_id: zone.data for zone_id, zone in (*outdoor.items(), *indoor.items())}
        sessions = sorted(
            (load for zone in zones.values() for load in zone.sessions),
            key=lambda load: load.started_at,
        )
        for load in sessions:
            if load.available and load.progress_pct < 100.0:
                load.move_alternatives = self._find_move_alternatives(
                    update, load, outdoor, indoor
                )
        best_zone = select_best_zone(zones.values())
        starts = self._find_start_options(update, outdoor, indoor)
        best_start = choose_start(starts)
        if best_start is None or best_start.wait_hours:
            self._good_to_hang_since = None
        elif self._good_to_hang_since is None:
            self._good_to_hang_since = update.now
        if not update.waiting and best_zone is not None:
            self._announce_hanging(update, best_start)
        for event_name, payload in update.events:
            self.hass.bus.async_fire(event_name, payload)
        return AirDryData(
            zones=zones,
            best_zone_id=best_zone.spec.zone_id if best_zone else None,
            best_zone_name=best_zone.spec.name if best_zone else None,
            active_sessions_count=len(sessions),
            sessions=sessions,
            outdoor_conditions=update.outdoor,
            best_start=best_start,
            drying_hours_now=min(
                (start.drying_hours for start in starts if not start.wait_hours), default=None
            ),
            good_to_hang_since=self._good_to_hang_since,
        )

    def _announce_hanging(self, update: _Update, best_start: StartOption | None) -> None:
        """Announce a good time to hang laundry, if waiting was better until now.

        Good times at night are announced in the morning, unless they are over by then.
        """
        if best_start is None or best_start.wait_hours:
            if self._better_later_since is None:
                self._better_later_since = update.now
            if self._announce_good_time is None or (
                update.now - self._better_later_since >= timedelta(minutes=GOOD_TIME_REARM_MINUTES)
            ):
                self._announce_good_time = True
            return
        self._better_later_since = None
        if not self._announce_good_time:
            self._announce_good_time = False
        elif HANG_FROM_HOUR <= dt_util.as_local(update.now).hour < HANG_UNTIL_HOUR:
            self._announce_good_time = False
            update.events.append(
                (
                    EVENT_GOOD_TIME_TO_HANG,
                    {
                        "entry_id": self.entry.entry_id,
                        "zone_id": best_start.zone_id,
                        "zone_name": best_start.zone_name,
                        "drying_hours": round(best_start.drying_hours, 1),
                        "estimated_ready": best_start.estimated_ready.isoformat(),
                    },
                )
            )

    def _find_start_options(
        self, update: _Update, outdoor: dict[str, _OutdoorZone], indoor: dict[str, _IndoorZone]
    ) -> list[StartOption]:
        """Find when to hang a new load in each zone, and return the options of all zones."""
        load = self._new_normal_load()
        local_tz = dt_util.get_default_time_zone()
        # Later hours are only known while there is a forecast
        forecast_end = (
            update.forecast[-1].dt + timedelta(hours=1) if update.forecast else update.now
        )
        found: list[StartOption] = []
        for zone in outdoor.values():
            if zone.data.available:
                options = find_start_options(
                    zone.data.spec,
                    self._outdoor_schedule(update, zone),
                    load,
                    hours_now=zone.normal_hours,
                    known_until=min(
                        forecast_end, update.now + timedelta(hours=MAX_SIMULATION_HOURS)
                    ),
                    local_tz=local_tz,
                )
                zone.data.best_start = choose_start(options)
                found.extend(options)

        slots = hourly_slots(update.now, local_tz)
        for zone in indoor.values():
            if zone.data.available:
                schedule, with_new_load = (
                    self._indoor_schedule(
                        update, zone.data.spec, zone.conditions, loads, template=slots
                    )
                    for loads in (zone.loads, [*zone.loads, load])
                )
                options = find_start_options(
                    zone.data.spec,
                    schedule,
                    load,
                    hours_now=zone.normal_hours,
                    known_until=update.now + timedelta(hours=MAX_SIMULATION_HOURS),
                    local_tz=local_tz,
                    slowdown=schedule_slowdown(with_new_load, schedule),
                )
                zone.data.best_start = choose_start(options)
                found.extend(options)
        return found

    def _new_normal_load(self) -> Load:
        """Return the load that the estimates for a new one are about."""
        return Load(factor=load_factor_for(LOAD_NORMAL, self._default_spin_speed()))

    def _default_spin_speed(self) -> int:
        return int(self._option(CONF_DEFAULT_SPIN_SPEED, DEFAULT_SPIN_SPEED))

    async def _async_start_update(self) -> _Update:
        """Gather what all zones need."""
        now = dt_util.utcnow()
        weather_id = self.entry.data.get(CONF_WEATHER_ENTITY)
        fallback_id = self.entry.data.get(CONF_FALLBACK_WEATHER_ENTITY)
        schedule_id = self.entry.data.get(CONF_HEATING_SCHEDULE_ENTITY)
        async_check_weather(self.hass, self.entry)
        async_check_entities(
            self.hass, self.entry, self._tracked_entities(), self._missing_since, now
        )
        try:
            forecast = await self._async_fetch_hourly_forecast(weather_id, now)
            if not forecast and fallback_id:
                forecast = await self._async_fetch_hourly_forecast(fallback_id, now)
            weekly_blocks = await self._async_fetch_heating_schedule(schedule_id, now)
        finally:
            self._force_forecast_refresh = False

        heating_on = True
        heating_next_event: datetime | None = None
        if schedule_id:
            schedule = self.hass.states.get(schedule_id)
            heating_on = schedule is not None and schedule.state == STATE_ON
            next_event = schedule.attributes.get("next_event") if schedule else None
            parsed = dt_util.parse_datetime(str(next_event)) if next_event else None
            heating_next_event = dt_util.as_utc(parsed) if parsed else None

        waiting_for_weather = bool(
            weather_id
            and not forecast
            and (now - self._started_at).total_seconds() < STARTUP_SENSOR_GRACE_SECONDS
        )
        outdoor, outdoor_available, _ = self._build_outdoor_conditions(forecast, now)
        return _Update(
            now=now,
            forecast=forecast,
            outdoor=outdoor,
            outdoor_available=outdoor_available,
            next_sunset=self._next_sunset(),
            heating_on=heating_on,
            heating_next_event=heating_next_event,
            heating_weekly_blocks=weekly_blocks,
            rain_threshold=int(self._option(CONF_RAIN_PROB_THRESHOLD, DEFAULT_RAIN_PROB_THRESHOLD)),
            waiting_for_weather=waiting_for_weather,
            waiting=waiting_for_weather,
        )

    async def _async_save_update(self, update: _Update) -> None:
        """Save what changed. Progress alone is saved less often."""
        save_progress = update.progress_changed and (
            self._last_passive_save is None
            or update.now - self._last_passive_save
            >= timedelta(minutes=PASSIVE_SAVE_INTERVAL_MINUTES)
        )
        if update.sessions_changed or save_progress:
            await self.store.async_save()
            self._last_passive_save = update.now

    def _update_outdoor_zone(self, update: _Update, sub: ConfigSubentry) -> _OutdoorZone:
        """Advance the loads in an outdoor zone and evaluate it."""
        spec = self._zone_spec(sub)
        conditions, available, waiting = self._build_outdoor_conditions(
            update.forecast,
            update.now,
            temp_override=sub.data.get(CONF_TEMP_SENSOR),
            hum_override=sub.data.get(CONF_HUMIDITY_SENSOR),
        )
        if waiting or update.waiting_for_weather:
            available = False
            update.waiting = True
        open_air = spec.zone_type == ZONE_TYPE_OUTDOOR
        psychrometrics = compute_psychrometrics(conditions.temp_c, conditions.rh_pct)
        normal = self._simulate_outdoor(update, spec, conditions, self._new_normal_load())
        self._set_zone_rate(
            spec.zone_id,
            available,
            normal.current_rate_pct_h,
            conditions.is_raining and open_air,
        )

        loads: list[SessionRuntimeData] = []
        results: list[tuple[OutdoorSimulationResult, AdviceResult]] = []
        for session in self.store.sessions.get(spec.zone_id, []):
            self._advance_load(update, spec, session)
            simulation = self._simulate_outdoor(update, spec, conditions, session.load)
            advice = self._outdoor_advice(update, spec, conditions, psychrometrics, simulation)
            if available:
                _note_first_estimate(session, update.now, simulation.hours, spec, psychrometrics)
                self._announce_dry(update, spec, session)
                self._announce_rain(update, spec, session, conditions, simulation, advice)
                self._announce_advice(update, spec, session, advice)
            results.append((simulation, advice))
            loads.append(
                _load_data(
                    spec,
                    session,
                    update.now,
                    simulation.hours,
                    available=available,
                    rain_alert=advice.rain_risk and open_air,
                )
            )
        if results:
            # Rain risk for any load outranks the load that takes longest
            simulation, advice = max(results, key=lambda r: (r[1].rain_risk, r[0].hours))
        else:
            simulation = normal
            advice = self._outdoor_advice(
                update, spec, conditions, psychrometrics, simulation, has_load=False
            )
        rain_soon = not conditions.is_raining and simulation.rain_expected

        return _OutdoorZone(
            conditions=conditions,
            normal_hours=normal.hours,
            rain=conditions.is_raining or (rain_soon and open_air),
            data=ZoneRuntimeData(
                **self._common_zone_data(
                    sub, spec, loads, available, rain_alert=advice.rain_risk and open_air
                ),
                psychrometrics=psychrometrics,
                advice=advice if available else _without_advice(advice),
                estimate_normal_hours=round(normal.hours, 1),
                rate_pct_h=round(normal.current_rate_pct_h, 2),
                outdoor_ah_gm3=round(psychrometrics.absolute_humidity_gm3, 1),
                delta_ah_gm3=0.0,
                rain_expected_at=simulation.first_rain_at if rain_soon else None,
                rain_probability=simulation.first_rain_prob if rain_soon else 0,
                max_wind_gust_kmh=round(simulation.max_wind_gust_kmh, 1),
                exceeds_48h=simulation.exceeds_48h,
            ),
        )

    def _update_indoor_zone(
        self, update: _Update, sub: ConfigSubentry, best_outdoor: _OutdoorZone | None
    ) -> _IndoorZone:
        """Advance the loads in an indoor zone and evaluate it."""
        spec = self._zone_spec(sub)
        conditions, available = self._build_indoor_conditions(update, sub)
        psychrometrics = compute_psychrometrics(conditions.temp_c, conditions.rh_pct)
        rate = compute_indoor_rate(conditions, spec.calibration_factor)
        self._set_zone_rate(spec.zone_id, available, rate, False)

        sessions = self.store.sessions.get(spec.zone_id, [])
        for session in sessions:
            self._advance_load(update, spec, session)
        if available:
            conditions = replace(
                conditions,
                background_ah_gm3=self._background_humidity(
                    update, sessions, psychrometrics.absolute_humidity_gm3
                ),
            )
        self._watch_humidity(update, spec, sessions, conditions, psychrometrics, available)
        hanging = [session.load for session in sessions]
        new_load = self._new_normal_load()
        new_units = TOTAL_EFFECTIVE_UNITS * new_load.factor
        with_new_load = [*hanging, new_load]
        schedule = self._indoor_schedule(update, spec, conditions, hanging)
        normal_hours = estimate_indoor_schedule_hours(
            new_units, self._indoor_schedule(update, spec, conditions, with_new_load)
        )

        boost_schedule: list[ScheduleSlot] | None = None
        normal_boost_hours: float | None = None
        boosted = self._with_boost(conditions, sub) if available else None
        if boosted is not None:
            boost_schedule = self._indoor_schedule(update, spec, boosted, hanging)
            normal_boost_hours = round(
                estimate_indoor_schedule_hours(
                    new_units,
                    self._indoor_schedule(update, spec, boosted, with_new_load),
                ),
                1,
            )

        loads: list[SessionRuntimeData] = []
        for session in sessions:
            units = remaining_effective_units(session.progress_pct) * session.load.factor
            hours = estimate_indoor_schedule_hours(units, schedule)
            if available:
                _note_first_estimate(session, update.now, hours, spec, psychrometrics)
            self._announce_dry(update, spec, session)
            boost_hours: float | None = None
            if boost_schedule is not None and session.progress_pct < 100.0:
                boost_hours = estimate_indoor_schedule_hours(units, boost_schedule)
            loads.append(
                _load_data(
                    spec,
                    session,
                    update.now,
                    hours,
                    available=available,
                    boost_hours=boost_hours,
                )
            )

        advice = self._indoor_advice(
            update,
            sub,
            conditions,
            psychrometrics,
            max((load.time_remaining_hours for load in loads), default=normal_hours),
            best_outdoor,
        )
        if available:
            for session in sessions:
                self._announce_advice(update, spec, session, advice)

        return _IndoorZone(
            conditions=conditions,
            normal_hours=normal_hours,
            rate_pct_h=rate,
            schedule=schedule,
            boosted=boosted,
            loads=hanging,
            data=ZoneRuntimeData(
                **self._common_zone_data(sub, spec, loads, available),
                psychrometrics=psychrometrics,
                advice=advice if available else _without_advice(advice),
                estimate_normal_hours=round(normal_hours, 1),
                estimate_normal_boost_hours=normal_boost_hours,
                rate_pct_h=round(rate, 2),
                outdoor_ah_gm3=(
                    round(conditions.outdoor_ah_gm3, 1) if update.outdoor_available else None
                ),
                delta_ah_gm3=(
                    round(psychrometrics.absolute_humidity_gm3 - conditions.outdoor_ah_gm3, 1)
                    if update.outdoor_available
                    else None
                ),
                manual_boost=conditions.manual_boost_active,
                has_manual_boost=bool(sub.data.get(CONF_HAS_MANUAL_BOOST)),
                humidity_watch=self.store.humidity_watches.get(spec.zone_id),
            ),
        )

    def _watch_humidity(
        self,
        update: _Update,
        spec: ZoneSpec,
        sessions: list[SessionState],
        conditions: IndoorConditions,
        psychrometrics: Psychrometrics,
        available: bool,
    ) -> None:
        """Notice from the humidity of a room that the laundry in it is dry."""
        watches = self.store.humidity_watches
        if not sessions:
            watches.pop(spec.zone_id, None)
            return
        session_ids = {session.session_id for session in sessions}
        if watch := watches.get(spec.zone_id):
            watch.set_loads(session_ids)
        if not available:
            return
        if watch is None:
            watch = watches[spec.zone_id] = HumidityWatch(
                session_ids, conditions.background_ah_gm3, update.now
            )
        watch.update(
            update.now,
            psychrometrics.absolute_humidity_gm3,
            conditions.outdoor_ah_gm3 if update.outdoor_available else None,
            disturbed=conditions.water_removed,
        )
        if not watch.seems_dry:
            return
        for session in sessions:
            if session.seems_dry_at is None:
                session.seems_dry_at = update.now
                update.sessions_changed = True
                self._announce(
                    update, EVENT_SEEMS_DRY, spec, session, load_type=session.load_type
                )

    @staticmethod
    def _background_humidity(
        update: _Update, sessions: list[SessionState], current_ah_gm3: float
    ) -> float:
        """Return the absolute humidity that a room would have without its loads.

        That is what it had when the first of the damp loads was hung there, or what it has
        now if that is less.
        """
        background = min(
            (
                session.room_ah_gm3
                for session in sessions
                if session.room_ah_gm3 is not None and session.progress_pct < 100.0
            ),
            default=current_ah_gm3,
        )
        for session in sessions:
            if session.room_ah_gm3 is None:
                session.room_ah_gm3 = background
                update.sessions_changed = True
        return min(background, current_ah_gm3)

    def _zone_spec(self, sub: ConfigSubentry) -> ZoneSpec:
        """Return the zone's configuration with its manual and learned calibration."""
        manual = _manual_calibration(sub)
        learned, _ = self._auto_calibration_info(sub.subentry_id)
        return ZoneSpec(
            zone_id=sub.subentry_id,
            name=sub.title,
            zone_type=str(sub.data.get(CONF_ZONE_TYPE, ZONE_TYPE_INDOOR)),
            wind_exposure=str(sub.data.get(CONF_WIND_EXPOSURE, WIND_EXPOSED)),
            sun_exposure=str(sub.data.get(CONF_SUN_EXPOSURE, SUN_FULL)),
            calibration_factor=clamp(
                manual * learned, MIN_EFFECTIVE_CALIBRATION_FACTOR, MAX_CALIBRATION_FACTOR
            ),
        )

    def _common_zone_data(
        self,
        sub: ConfigSubentry,
        spec: ZoneSpec,
        loads: list[SessionRuntimeData],
        available: bool,
        rain_alert: bool = False,
    ) -> dict[str, Any]:
        """Return the fields of ZoneRuntimeData that indoor and outdoor zones share."""
        next_load_type = self.store.load_types.get(
            spec.zone_id, str(self._option(CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL))
        )
        if next_load_type not in LOAD_TYPES:
            next_load_type = LOAD_NORMAL
        next_load_size = self.store.load_sizes.get(spec.zone_id)
        if next_load_size not in LOAD_SIZES:
            next_load_size = LOAD_SIZE_MEDIUM
        longest = max(loads, key=lambda load: load.time_remaining_hours, default=None)
        if not loads:
            status = STATUS_IDLE
        elif rain_alert:
            status = STATUS_RAIN_ALERT
        elif all(load.status == STATUS_DRY for load in loads):
            status = STATUS_DRY
        else:
            status = STATUS_DRYING
        learned, samples = self._auto_calibration_info(spec.zone_id)
        return {
            "spec": spec,
            "subentry": sub,
            "suggested_area": self._area_name_for(sub.data.get(CONF_AREA_ID)),
            "available": available,
            "status": status,
            "load_type": longest.load_type if longest else next_load_type,
            "next_load_type": next_load_type,
            "next_load_size": next_load_size,
            "session_active": bool(loads),
            "active_loads_count": len(loads),
            "sessions": loads,
            "started_at": min((load.started_at for load in loads), default=None),
            "progress_pct": min((load.progress_pct for load in loads), default=0.0),
            "time_remaining_hours": longest.time_remaining_hours if longest else None,
            "time_remaining_boost_hours": longest.time_remaining_boost_hours if longest else None,
            "estimated_ready": _all_ready_at(loads),
            "estimated_ready_boost": longest.estimated_ready_boost if longest else None,
            "manual_calibration_factor": round(_manual_calibration(sub), 3),
            "auto_calibration_factor": round(learned, 3),
            "auto_calibration_samples": samples,
            "effective_calibration_factor": round(spec.calibration_factor, 3),
            "accuracy": zone_accuracy(self.history.loads, spec.zone_id),
        }

    def _simulate_outdoor(
        self,
        update: _Update,
        spec: ZoneSpec,
        conditions: OutdoorConditions,
        load: Load,
    ) -> OutdoorSimulationResult:
        return simulate_outdoor_drying(
            remaining_units_normal=remaining_effective_units(load.progress_pct) * load.factor,
            current=conditions,
            forecast=update.forecast,
            zone=spec,
            rain_prob_threshold=update.rain_threshold,
            now_dt=update.now,
            load_factor=load.factor,
        )

    def _outdoor_advice(
        self,
        update: _Update,
        spec: ZoneSpec,
        conditions: OutdoorConditions,
        psychrometrics: Psychrometrics,
        simulation: OutdoorSimulationResult,
        has_load: bool = True,
    ) -> AdviceResult:
        ready = ready_at(update.now, simulation.hours)
        return evaluate_outdoor_advice(
            conditions,
            psychrometrics,
            simulation,
            zone_type=spec.zone_type,
            wind_gust_threshold_kmh=float(
                self._option(CONF_WIND_GUST_THRESHOLD, DEFAULT_WIND_GUST_THRESHOLD)
            ),
            finishes_after_sunset=update.next_sunset is not None
            and (ready is None or ready > update.next_sunset),
            has_load=has_load,
        )

    @staticmethod
    def _outdoor_schedule(update: _Update, zone: _OutdoorZone) -> list[ScheduleSlot]:
        return build_outdoor_schedule(
            zone.conditions, update.forecast, zone.data.spec, update.rain_threshold, update.now
        )

    def _indoor_schedule(
        self,
        update: _Update,
        spec: ZoneSpec,
        conditions: IndoorConditions,
        loads: list[Load],
        template: list[ScheduleSlot] | None = None,
    ) -> list[ScheduleSlot]:
        return build_indoor_schedule_from_conditions(
            cond=conditions,
            calibration_factor=spec.calibration_factor,
            now_dt=update.now,
            template_schedule=template,
            local_tz=dt_util.get_default_time_zone(),
            weekly_blocks=update.heating_weekly_blocks,
            next_event=update.heating_next_event,
            loads=loads,
        )

    def _is_on(self, entity_id: str | None) -> bool:
        state = self.hass.states.get(entity_id) if entity_id else None
        return state is not None and state.state == STATE_ON

    def _build_indoor_conditions(
        self, update: _Update, sub: ConfigSubentry
    ) -> tuple[IndoorConditions, bool]:
        """Return (conditions, available). Without readings the conditions hold placeholders."""
        temp_c, waiting_t = self._read_float_cached(sub.data.get(CONF_TEMP_SENSOR), update.now)
        rh_pct, waiting_h = self._read_float_cached(sub.data.get(CONF_HUMIDITY_SENSOR), update.now)
        if waiting_t or waiting_h:
            update.waiting = True
        available = temp_c is not None and rh_pct is not None
        temp_c = 20.0 if temp_c is None else temp_c
        rh_pct = clamp(55.0 if rh_pct is None else rh_pct, 1.0, 100.0)

        # Without outdoor readings assume outdoor air like the room's, which
        # neither favors nor discourages opening a window
        outdoor_air = (
            compute_psychrometrics(update.outdoor.temp_c, update.outdoor.rh_pct)
            if update.outdoor_available
            else compute_psychrometrics(temp_c, rh_pct)
        )
        conditions = IndoorConditions(
            temp_c=temp_c,
            rh_pct=rh_pct,
            outdoor_ah_gm3=outdoor_air.absolute_humidity_gm3,
            window_open=any(map(self._is_on, sub.data.get(CONF_WINDOW_SENSORS) or [])),
            heater_active=self._heater_active(sub, temp_c),
            heating_schedule_on=update.heating_on,
            dehumidifier_active=self._is_on(sub.data.get(CONF_DEHUMIDIFIER_ENTITY)),
            ac_mode=active_ac_mode(self.hass, sub.data.get(CONF_AC_ENTITY)),
            fan_active=any(map(self._is_on, sub.data.get(CONF_FAN_ENTITIES) or [])),
            manual_boost_active=bool(sub.data.get(CONF_HAS_MANUAL_BOOST))
            and self.store.manual_boosts.get(sub.subentry_id, False),
            room_size_m2=float(sub.data.get(CONF_ROOM_SIZE, DEFAULT_ROOM_SIZE_M2)),
        )
        return conditions, available

    def _with_boost(
        self, conditions: IndoorConditions, sub: ConfigSubentry
    ) -> IndoorConditions | None:
        """Return the conditions with the zone's best device on, or None if there's nothing to add."""
        if (
            conditions.manual_boost_active
            or conditions.fan_active
            or conditions.ac_mode != "off"
            or conditions.dehumidifier_active
        ):
            return None
        if sub.data.get(CONF_DEHUMIDIFIER_ENTITY):
            return replace(conditions, dehumidifier_active=True)
        if ac := sub.data.get(CONF_AC_ENTITY):
            mode = HVACMode.DRY if conditions.temp_c >= 20.0 else HVACMode.HEAT
            if supports_mode(self.hass, ac, mode):
                return replace(conditions, ac_mode=mode.value)
        if sub.data.get(CONF_HAS_MANUAL_BOOST) or sub.data.get(CONF_FAN_ENTITIES):
            return replace(conditions, manual_boost_active=True)
        return None

    def _heater_targets(self, sub: ConfigSubentry) -> list[tuple[str, float | None]]:
        """Return (mode, target temperature) of each heater that is available."""
        states = [
            self.hass.states.get(entity_id) for entity_id in sub.data.get(CONF_HEATER_ENTITIES) or []
        ]
        return [
            (
                state.state,
                climate_to_celsius(
                    self.hass,
                    _first_not_none(
                        state.attributes.get("temperature"),
                        # Thermostats that heat and cool can have a range instead
                        state.attributes.get("target_temp_low"),
                    ),
                ),
            )
            for state in states
            if state is not None and state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
        ]

    def _heater_active(self, sub: ConfigSubentry, room_temp_c: float) -> bool:
        return any(
            mode in (HVACMode.HEAT, HVACMode.AUTO, HVACMode.HEAT_COOL)
            and (target is None or target >= room_temp_c + 0.5)
            for mode, target in self._heater_targets(sub)
        )

    def _indoor_advice(
        self,
        update: _Update,
        sub: ConfigSubentry,
        conditions: IndoorConditions,
        psychrometrics: Psychrometrics,
        estimated_hours: float,
        best_outdoor: _OutdoorZone | None,
    ) -> AdviceResult:
        dehumidifier = sub.data.get(CONF_DEHUMIDIFIER_ENTITY)
        ac = sub.data.get(CONF_AC_ENTITY)
        fans = sub.data.get(CONF_FAN_ENTITIES) or []
        heaters = sub.data.get(CONF_HEATER_ENTITIES) or []
        # Advice for a device that can't be controlled right now has no action
        heater = first_available(self.hass, heaters)
        return evaluate_indoor_advice(
            conditions,
            psychrometrics,
            outdoor_temp_c=(
                update.outdoor.temp_c if update.outdoor_available else conditions.temp_c
            ),
            outdoor_is_raining=update.outdoor.is_raining,
            has_dehumidifier=bool(dehumidifier),
            dehumidifier_entity=first_available(self.hass, [dehumidifier]),
            has_ac=bool(ac),
            ac_entity=first_available(self.hass, [ac]),
            ac_can_dry=supports_mode(self.hass, ac, HVACMode.DRY),
            ac_can_heat=supports_mode(self.hass, ac, HVACMode.HEAT),
            has_fan=bool(fans),
            fan_entity=first_available(self.hass, fans),
            has_heater=bool(heaters),
            heater_entity=heater,
            heater_can_heat=heating_mode(self.hass, heater) is not None,
            heater_can_turn_off=supports_mode(self.hass, heater, HVACMode.OFF),
            has_manual_boost=bool(sub.data.get(CONF_HAS_MANUAL_BOOST)),
            manual_boost_entity=None,
            has_heating_schedule=bool(self.entry.data.get(CONF_HEATING_SCHEDULE_ENTITY)),
            heater_target_temp=_first_not_none(
                *(target for _, target in self._heater_targets(sub))
            ),
            mold_rh_threshold=float(self._option(CONF_MOLD_RH_THRESHOLD, DEFAULT_MOLD_RH_THRESHOLD)),
            estimated_hours=estimated_hours,
            best_outdoor_hours=best_outdoor.normal_hours if best_outdoor else None,
            best_outdoor_name=best_outdoor.data.spec.name if best_outdoor else None,
        )

    def _advance_load(self, update: _Update, spec: ZoneSpec, session: SessionState) -> None:
        """Count the drying since the last update."""
        if not session.session_id:
            session.session_id = uuid4().hex[:8]
            update.sessions_changed = True
        if self._credit_drying(session, spec.zone_id, update.now):
            update.progress_changed = True

    def _announce(
        self, update: _Update, event: str, spec: ZoneSpec, session: SessionState, **data: Any
    ) -> None:
        """Fire an event about a load once the update is saved."""
        payload = {
            "entry_id": self.entry.entry_id,
            "session_id": session.session_id,
            "label": session.label,
            "zone_id": spec.zone_id,
            "zone_name": spec.name,
            **data,
        }
        update.events.append((event, payload))

    def _announce_dry(self, update: _Update, spec: ZoneSpec, session: SessionState) -> None:
        if session.progress_pct < 100.0 or session.dry_event_sent:
            return
        session.dry_event_sent = True
        if session.damp_at is None:
            session.dry_at = update.now
        update.sessions_changed = True
        self._announce(update, EVENT_ESTIMATED_DRY, spec, session, load_type=session.load_type)

    def _announce_rain(
        self,
        update: _Update,
        spec: ZoneSpec,
        session: SessionState,
        conditions: OutdoorConditions,
        simulation: OutdoorSimulationResult,
        advice: AdviceResult,
    ) -> None:
        """Alert once if rain threatens a load within 2 hours, and again for later rain."""
        in_hours = simulation.first_rain_in_hours
        imminent = conditions.is_raining or (in_hours is not None and in_hours <= 2)
        if not (advice.rain_risk and imminent):
            if not session.rain_alert_sent:
                return
            # Alert again for later rain, but not for every shower or
            # forecast change in the same wet spell
            if session.rain_clear_since is None:
                session.rain_clear_since = update.now
            elif update.now - session.rain_clear_since >= timedelta(
                minutes=RAIN_ALERT_REARM_MINUTES
            ):
                session.rain_clear_since = None
                session.rain_alert_sent = False
                update.sessions_changed = True
            return
        session.rain_clear_since = None
        if session.rain_alert_sent:
            return
        session.rain_alert_sent = True
        update.sessions_changed = True
        self._announce(
            update,
            EVENT_RAIN_ALERT,
            spec,
            session,
            raining_now=conditions.is_raining,
            rain_expected_at=(
                simulation.first_rain_at.isoformat() if simulation.first_rain_at else None
            ),
            rain_probability=simulation.first_rain_prob,
        )

    def _announce_advice(
        self, update: _Update, spec: ZoneSpec, session: SessionState, advice: AdviceResult
    ) -> None:
        previous = session.last_primary_advice
        if previous == advice.primary_code:
            return
        session.last_primary_advice = advice.primary_code
        update.sessions_changed = True
        if previous is not None:
            self._announce(
                update,
                EVENT_ADVICE_CHANGED,
                spec,
                session,
                previous_advice=previous,
                primary_advice=advice.primary_code,
            )

    def _find_move_alternatives(
        self,
        update: _Update,
        load: SessionRuntimeData,
        outdoor: dict[str, _OutdoorZone],
        indoor: dict[str, _IndoorZone],
    ) -> list[MoveAlternative]:
        """Estimate moving a load to each other zone, now or at the best time."""
        from_outdoor = outdoor.get(load.zone_id)
        from_indoor = indoor.get(load.zone_id)
        open_air = from_outdoor is not None and from_outdoor.data.spec.zone_type == ZONE_TYPE_OUTDOOR
        outdoor_schedule = self._outdoor_schedule(update, from_outdoor) if from_outdoor else None

        alternatives: list[MoveAlternative] = []
        for zone_id, target in outdoor.items():
            if zone_id == load.zone_id or not target.data.available:
                continue
            source_schedule = outdoor_schedule
            if from_indoor:
                # Both schedules need the same time slots
                source_schedule = self._indoor_schedule(
                    update,
                    from_indoor.data.spec,
                    from_indoor.conditions,
                    from_indoor.loads,
                    template=self._outdoor_schedule(update, target),
                )
            alternatives.append(
                compute_move_alternative_outdoor(
                    dst_spec=target.data.spec,
                    dst_current=target.conditions,
                    forecast=update.forecast,
                    progress_pct=load.progress_pct,
                    load_factor=load.model.factor,
                    current_remaining_hours=load.time_remaining_hours,
                    rain_prob_threshold=update.rain_threshold,
                    now_dt=update.now,
                    src_schedule=source_schedule,
                    src_open_air=open_air,
                )
            )
        for zone_id, target in indoor.items():
            if zone_id == load.zone_id or not target.data.available:
                continue
            # The load would dry together with those that hang there
            loads = [*target.loads, load.model]
            target_schedule = self._indoor_schedule(
                update, target.data.spec, target.conditions, loads, template=outdoor_schedule
            )
            schedule_without_load = target.schedule
            if outdoor_schedule is not None:
                # Both schedules need the same time slots
                schedule_without_load = self._indoor_schedule(
                    update,
                    target.data.spec,
                    target.conditions,
                    target.loads,
                    template=outdoor_schedule,
                )
            boost_schedule = (
                self._indoor_schedule(update, target.data.spec, target.boosted, loads)
                if target.boosted
                else None
            )
            alternatives.append(
                compute_move_alternative_indoor(
                    dst_spec=target.data.spec,
                    dst_rate_pct_h=target.rate_pct_h,
                    progress_pct=load.progress_pct,
                    load_factor=load.model.factor,
                    current_remaining_hours=load.time_remaining_hours,
                    now_dt=update.now,
                    src_schedule=from_indoor.schedule if from_indoor else outdoor_schedule,
                    src_open_air=open_air,
                    dst_schedule=target_schedule,
                    dst_boost_schedule=boost_schedule,
                    dst_schedule_without_load=schedule_without_load,
                )
            )
        alternatives.sort(key=lambda a: (a.rain_risk, a.time_remaining_hours))
        return alternatives

    def resolve_zone_id(self, zone_ref: str) -> str:
        """Resolve a zone's device ID, subentry ID, or case-insensitive name."""
        ref = zone_ref.strip()
        if ref in self.entry.subentries:
            return ref
        device = dr.async_get(self.hass).async_get(ref)
        if device:
            for sub in self._zone_subentries():
                if zone_identifier(self.entry.entry_id, sub.subentry_id) in device.identifiers:
                    return sub.subentry_id
        ref_lower = ref.lower()
        for sub in self._zone_subentries():
            if sub.title.lower() == ref_lower:
                return sub.subentry_id
        raise unknown_zone_error(self.hass, zone_ref)

    def _zone_name(self, zone_id: str) -> str:
        return self.entry.subentries[zone_id].title

    def find_session(
        self, session_id: str, zone_ref: str | None = None
    ) -> tuple[str, SessionState]:
        """Locate an active drying session, which has to be in the zone if one is given."""
        sid = session_id.strip()
        for zone_id, zone_sessions in self.store.sessions.items():
            for session in zone_sessions:
                if session.session_id != sid:
                    continue
                if zone_ref is not None and (asked := self.resolve_zone_id(zone_ref)) != zone_id:
                    raise input_error(
                        "session_not_in_zone", session_id=session_id, zone=self._zone_name(asked)
                    )
                return zone_id, session
        raise input_error("unknown_session", session_id=session_id)

    def _find_sessions(self, zone_ref: str) -> tuple[str, list[SessionState]]:
        """Return the zone ID and the active drying sessions of a zone that has any."""
        zone_id = self.resolve_zone_id(zone_ref)
        sessions = self.store.sessions.get(zone_id)
        if not sessions:
            raise input_error("no_active_load", zone=self._zone_name(zone_id))
        return zone_id, sessions

    def _save_now_marker(self) -> None:
        self._last_passive_save = dt_util.utcnow()

    async def async_start_drying(
        self,
        zone_id: str,
        load_type: str | None = None,
        initial_progress: float = 0.0,
        label: str | None = None,
        replace_existing: bool = False,
        load_size: str | None = None,
        spin_speed: int | None = None,
    ) -> dict[str, Any]:
        """Start a new drying load in a zone (supports multiple concurrent loads per zone)."""
        resolved_id = self.resolve_zone_id(zone_id)
        default_load = str(self._option(CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL))
        chosen_load = load_type or self.store.load_types.get(resolved_id, default_load)
        if chosen_load not in LOAD_TYPES:
            raise input_error("invalid_load_type", load_type=chosen_load)
        chosen_size = load_size or self.data.zones[resolved_id].next_load_size

        existing = list(self.store.sessions.get(resolved_id, []))
        replaced: list[SessionState] = []
        if replace_existing:
            existing, replaced = [], existing
        elif len(existing) >= MAX_SESSIONS_PER_ZONE:
            raise input_error(
                "too_many_loads", maximum=MAX_SESSIONS_PER_ZONE, zone=self._zone_name(resolved_id)
            )

        now = dt_util.utcnow()
        init_p = clamp(float(initial_progress), 0.0, 100.0)
        initial_units = max(0.0, TOTAL_EFFECTIVE_UNITS - remaining_effective_units(init_p))
        new_session = SessionState(
            session_id=uuid4().hex[:8],
            label=str(label).strip() if label else None,
            started_at=now,
            load_type=chosen_load,
            load_size=chosen_size,
            spin_speed=spin_speed or self._default_spin_speed(),
            progress_pct=init_p,
            initial_units=initial_units,
            delivered_units=initial_units,
            last_tick_at=now,
        )
        for session in replaced:
            self._credit_drying(session, resolved_id, now)
        existing.append(new_session)
        self.store.load_types[resolved_id] = chosen_load
        self.store.load_sizes[resolved_id] = chosen_size
        self.store.sessions[resolved_id] = existing
        if replaced:
            await self._async_remember(replaced, resolved_id, now, FEEDBACK_NONE, replaced=True)
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

        for session in replaced:
            self._announce_finished(
                session,
                resolved_id,
                now,
                FEEDBACK_NONE,
                {"applied": False, "reason": "replaced"},
                len(existing),
                replaced=True,
            )
        zone = self.data.zones[resolved_id]
        sess_rt = next(
            (s.as_dict() for s in zone.sessions if s.session_id == new_session.session_id),
            None,
        )
        self.hass.bus.async_fire(
            EVENT_SESSION_STARTED,
            {
                "entry_id": self.entry.entry_id,
                "session_id": new_session.session_id,
                "label": new_session.label,
                "zone_id": zone.spec.zone_id,
                "zone_name": zone.spec.name,
                "load_type": new_session.load_type,
                "load_size": new_session.load_size,
                "spin_speed": new_session.spin_speed,
                "estimated_hours": sess_rt["time_remaining_hours"] if sess_rt else zone.time_remaining_hours,
                "primary_advice": zone.advice.primary_code if zone.available else None,
            },
        )
        return {
            **self.build_evaluation_payload(resolved_id),
            "session": sess_rt,
        }

    async def async_move_drying(
        self,
        to_zone: str,
        from_zone: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Move an active drying load while preserving progress, start time, and units."""
        dst_id = self.resolve_zone_id(to_zone)
        if session_id:
            src_id, session = self.find_session(session_id, from_zone)
        elif from_zone:
            src_id, (session, *_) = self._find_sessions(from_zone)
        else:
            raise input_error("from_zone_or_session_required")

        if src_id == dst_id:
            zone = self.data.zones[dst_id]
            sess_rt = next(
                (s.as_dict() for s in zone.sessions if s.session_id == session.session_id),
                None,
            )
            return {**self.build_evaluation_payload(dst_id), "session": sess_rt}

        dst_list = list(self.store.sessions.get(dst_id, []))
        if len(dst_list) >= MAX_SESSIONS_PER_ZONE:
            raise input_error(
                "too_many_loads", maximum=MAX_SESSIONS_PER_ZONE, zone=self._zone_name(dst_id)
            )

        src_list = [s for s in self.store.sessions.get(src_id, []) if s.session_id != session.session_id]
        if src_list:
            self.store.sessions[src_id] = src_list
        else:
            self.store.sessions.pop(src_id, None)
            self.store.manual_boosts.pop(src_id, None)

        now = dt_util.utcnow()
        self._credit_drying(session, src_id, now)
        session.rain_alert_sent = False
        session.rain_clear_since = None
        session.units_before_move = session.delivered_units
        # What was learned about the load in the other zone doesn't say much about this one
        session.uncounted_units = session.damp_units = 0.0
        session.room_ah_gm3 = None
        session.seems_dry_at = None
        session.moved = True
        session.first_estimate = None
        session.last_tick_at = now
        dst_list.append(session)
        self.store.sessions[dst_id] = dst_list
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

        zone = self.data.zones[dst_id]
        sess_rt = next(
            (s.as_dict() for s in zone.sessions if s.session_id == session.session_id),
            None,
        )
        return {
            **self.build_evaluation_payload(dst_id),
            "session": sess_rt,
        }

    async def async_update_load(
        self,
        zone_id: str | None = None,
        session_id: str | None = None,
        load_type: str | None = None,
        label: str | None = None,
        load_size: str | None = None,
        spin_speed: int | None = None,
    ) -> dict[str, Any]:
        """Correct what an active load is, or its label. An empty label removes it."""
        if session_id:
            resolved_id, session = self.find_session(session_id, zone_id)
        elif zone_id:
            resolved_id, (session, *others) = self._find_sessions(zone_id)
            if others:
                raise input_error("several_loads", zone=self._zone_name(resolved_id))
        else:
            raise input_error("zone_or_session_required")

        if load_type or load_size or spin_speed:
            self._credit_drying(session, resolved_id, dt_util.utcnow())
            correct_load(session, load_type, load_size, spin_speed)
            session.first_estimate = None
        if label is not None:
            session.label = label.strip() or None
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()
        return self._load_payload(resolved_id, session)

    def _find_checked_load(
        self, zone_id: str | None, session_id: str | None
    ) -> tuple[str, SessionState]:
        """Return the zone ID and the load, the most advanced one if only the zone is given."""
        if session_id:
            return self.find_session(session_id, zone_id)
        if not zone_id:
            raise input_error("zone_or_session_required")
        resolved_id, sessions = self._find_sessions(zone_id)
        return resolved_id, max(
            sessions, key=lambda s: (s.progress_pct, -s.started_at.timestamp())
        )

    def _calibrate(
        self, zone_id: str, session: SessionState, feedback: str, now: datetime
    ) -> dict[str, Any]:
        """Learn from how dry a load was, and return a summary."""
        if not self._option(CONF_AUTO_CALIBRATION, DEFAULT_AUTO_CALIBRATION):
            return {"applied": False, "reason": "disabled"}
        factor, samples = self._auto_calibration_info(zone_id)
        result = compute_calibration_update(
            current_factor=factor,
            delivered_units=session.delivered_units,
            feedback=feedback,
            elapsed_hours=_elapsed_hours(session, now),
            units_elsewhere=session.units_before_move,
            uncounted_units=session.uncounted_units,
            damp_units=session.damp_units,
        )
        if result.applied:
            samples += 1
            self.store.auto_calibration[zone_id] = {
                "factor": result.new_factor,
                "samples": samples,
                "last_updated": now.isoformat(),
            }
        return {
            "applied": result.applied,
            "reason": result.reason,
            "old_factor": result.old_factor,
            "new_factor": result.new_factor,
            "samples": samples,
        }

    async def async_finish_drying(
        self,
        zone_id: str | None = None,
        session_id: str | None = None,
        feedback: str = FEEDBACK_NONE,
    ) -> dict[str, Any]:
        """Finish an active drying load and optionally apply censoring-safe calibration."""
        resolved_id, session = self._find_checked_load(zone_id, session_id)
        remaining = [
            s for s in self.store.sessions.get(resolved_id, []) if s.session_id != session.session_id
        ]
        if remaining:
            self.store.sessions[resolved_id] = remaining
        else:
            self.store.sessions.pop(resolved_id, None)
            self.store.manual_boosts.pop(resolved_id, None)

        now = dt_util.utcnow()
        self._credit_drying(session, resolved_id, now)
        calibration = self._calibrate(resolved_id, session, feedback, now)
        await self._async_remember([session], resolved_id, now, feedback)
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

        return self._announce_finished(
            session, resolved_id, now, feedback, calibration, len(remaining)
        )

    async def async_keep_drying(
        self, zone_id: str | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        """Keep a load that is still damp, and learn that its zone dries slower."""
        resolved_id, session = self._find_checked_load(zone_id, session_id)
        now = dt_util.utcnow()
        self._credit_drying(session, resolved_id, now)
        sub = self.entry.subentries[resolved_id]
        old_factor = self._zone_spec(sub).calibration_factor
        calibration = self._calibrate(resolved_id, session, FEEDBACK_STILL_DAMP, now)
        set_back_damp_load(session, self._zone_spec(sub).calibration_factor / old_factor)
        session.damp_at = now
        watch = self.store.humidity_watches.get(resolved_id)
        if watch is not None and watch.dry:
            watch.found_damp = True
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()
        return {**self._load_payload(resolved_id, session), "calibration": calibration}

    def _load_payload(self, zone_id: str, session: SessionState) -> dict[str, Any]:
        """Return the details of a zone and one of its loads."""
        load = next(
            s for s in self.data.zones[zone_id].sessions if s.session_id == session.session_id
        )
        return {**self.build_evaluation_payload(zone_id), "session": load.as_dict()}

    async def _async_remember(
        self,
        sessions: list[SessionState],
        zone_id: str,
        now: datetime,
        feedback: str,
        replaced: bool = False,
    ) -> None:
        """Add closed loads to the history."""

        def _hours_until(session: SessionState, when: datetime | None) -> float | None:
            return _elapsed_hours(session, when) if when else None

        await self.history.async_add(
            [
                {
                    "session_id": session.session_id,
                    "label": session.label,
                    "zone_id": zone_id,
                    "zone_name": self._zone_name(zone_id),
                    "load_type": session.load_type,
                    "load_size": session.load_size,
                    "spin_speed": session.spin_speed,
                    "started_at": session.started_at.isoformat(),
                    "finished_at": now.isoformat(),
                    "estimated_hours": None,
                    "temperature_c": None,
                    "humidity_pct": None,
                    "calibration_factor": None,
                    **(session.first_estimate or {}),
                    "estimated_dry_after_hours": _hours_until(session, session.dry_at),
                    "found_damp_hours": _hours_until(session, session.damp_at),
                    "seemed_dry_after_hours": _hours_until(session, session.seems_dry_at),
                    "elapsed_hours": _elapsed_hours(session, now),
                    "final_progress_pct": round(session.progress_pct, 1),
                    "feedback": feedback,
                    "moved": session.moved,
                    "replaced": replaced,
                }
                for session in sessions
            ]
        )

    def _announce_finished(
        self,
        session: SessionState,
        zone_id: str,
        now: datetime,
        feedback: str,
        calibration: dict[str, Any],
        remaining_in_zone: int,
        replaced: bool = False,
    ) -> dict[str, Any]:
        """Fire the finished event for a closed load and return its summary."""
        sub = self.entry.subentries.get(zone_id)
        summary = {
            "entry_id": self.entry.entry_id,
            "session_id": session.session_id,
            "label": session.label,
            "zone_id": zone_id,
            "zone_name": sub.title if sub else zone_id,
            "load_type": session.load_type,
            "load_size": session.load_size,
            "spin_speed": session.spin_speed,
            "estimated_hours": (session.first_estimate or {}).get("estimated_hours"),
            "elapsed_hours": _elapsed_hours(session, now),
            "final_progress_pct": round(session.progress_pct, 1),
            "delivered_units": round(session.delivered_units, 1),
            "feedback": feedback,
            "calibration": calibration,
            "remaining_in_zone": remaining_in_zone,
            "replaced": replaced,
        }
        self.hass.bus.async_fire(EVENT_SESSION_FINISHED, summary)
        return summary

    async def async_reset_calibration(self, zone_id: str) -> dict[str, Any]:
        """Reset learned auto-calibration factor back to 1.0 for a zone."""
        resolved_id = self.resolve_zone_id(zone_id)
        self.store.auto_calibration.pop(resolved_id, None)
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()
        return self.build_evaluation_payload(resolved_id)

    async def async_set_load_type(self, zone_id: str, load_type: str) -> None:
        """Select the load type for the next load in a zone."""
        if load_type not in LOAD_TYPES:
            raise input_error("invalid_load_type", load_type=load_type)
        resolved_id = self.resolve_zone_id(zone_id)
        self.store.load_types[resolved_id] = load_type
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

    async def async_set_load_size(self, zone_id: str, load_size: str) -> None:
        """Select the size of the next load in a zone."""
        self.store.load_sizes[self.resolve_zone_id(zone_id)] = load_size
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

    async def async_set_manual_boost(self, zone_id: str, enabled: bool) -> None:
        """Toggle the manual AC/fan boost flag for an indoor zone."""
        resolved_id = self.resolve_zone_id(zone_id)
        self.store.manual_boosts[resolved_id] = enabled
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

    async def async_apply_recommended_action(
        self,
        zone_id: str,
        action_type: str | None = None,
    ) -> dict[str, Any]:
        """Execute a recommended device control action for a zone."""
        resolved_id = self.resolve_zone_id(zone_id)
        zone = self.data.zones[resolved_id]
        chosen: RecommendedAction | None = None
        for rec in zone.advice.recommended_actions:
            if action_type is None or rec.action_type == action_type:
                chosen = rec
                break
        if chosen is None:
            raise action_error("no_recommended_action", zone=zone.spec.name)

        if chosen.action_type == ACTION_MANUAL_BOOST_ON:
            await self.async_set_manual_boost(resolved_id, True)
        else:
            await async_run_action(self.hass, chosen)

        await self.async_refresh()
        return {
            "executed_action": chosen.as_dict(),
            "zone": self.build_evaluation_payload(resolved_id),
        }

    def _serialize_zone(self, zone: ZoneRuntimeData) -> dict[str, Any]:
        payload = {
            "entry_id": self.entry.entry_id,
            "zone_id": zone.spec.zone_id,
            "name": zone.spec.name,
            "zone_type": zone.spec.zone_type,
            "area": zone.suggested_area,
            "available": zone.available,
            "status": zone.status,
            "load_type": zone.load_type,
            "session_active": zone.session_active,
            "active_loads_count": zone.active_loads_count,
            "sessions": [s.as_dict() for s in zone.sessions],
            "started_at": zone.started_at.isoformat() if zone.started_at else None,
            "progress_pct": zone.progress_pct,
            "estimate_normal_hours": zone.estimate_normal_hours,
            "estimate_normal_boost_hours": zone.estimate_normal_boost_hours,
            "time_remaining_hours": zone.time_remaining_hours,
            "time_remaining_boost_hours": zone.time_remaining_boost_hours,
            "estimated_ready": zone.estimated_ready.isoformat() if zone.estimated_ready else None,
            "estimated_ready_boost": (
                zone.estimated_ready_boost.isoformat() if zone.estimated_ready_boost else None
            ),
            "temperature_c": round(zone.psychrometrics.temp_c, 1),
            "humidity_pct": round(zone.psychrometrics.rh_pct, 1),
            "vpd_kpa": round(zone.psychrometrics.vpd_kpa, 2),
            "wet_bulb_c": round(zone.psychrometrics.wet_bulb_c, 1),
            "wet_bulb_depression_c": round(zone.psychrometrics.wet_bulb_depression_c, 1),
            "absolute_humidity_gm3": round(zone.psychrometrics.absolute_humidity_gm3, 1),
            "outdoor_ah_gm3": zone.outdoor_ah_gm3,
            "delta_ah_gm3": zone.delta_ah_gm3,
            "dew_point_c": round(zone.psychrometrics.dew_point_c, 1),
            "primary_advice": zone.advice.primary_code,
            "advice_codes": [item.code for item in zone.advice.items],
            "advice_items": [
                {"code": item.code, "severity": item.severity, "params": item.params}
                for item in zone.advice.items
            ],
            "recommended_actions": [rec.as_dict() for rec in zone.advice.recommended_actions],
            "rain_risk": zone.advice.rain_risk,
            "rain_expected_at": (
                zone.rain_expected_at.isoformat() if zone.rain_expected_at else None
            ),
            "rain_probability": zone.rain_probability,
            "mold_risk": zone.advice.mold_risk,
            "max_wind_gust_kmh": zone.max_wind_gust_kmh,
            "exceeds_48h": zone.exceeds_48h,
            "manual_boost": zone.manual_boost,
            "has_manual_boost": zone.has_manual_boost,
            "seems_dry": zone.humidity_watch.seems_dry if zone.humidity_watch else None,
            "manual_calibration_factor": zone.manual_calibration_factor,
            "auto_calibration_factor": zone.auto_calibration_factor,
            "auto_calibration_samples": zone.auto_calibration_samples,
            "effective_calibration_factor": zone.effective_calibration_factor,
            "estimate_accuracy": zone.accuracy.as_dict() if zone.accuracy else None,
            "best_start": zone.best_start.as_dict() if zone.best_start else None,
        }
        if not zone.available:
            payload.update(dict.fromkeys(_READING_FIELDS))
        return payload

    def build_evaluation_payload(self, zone_id: str | None = None) -> dict[str, Any]:
        """Build a JSON-serializable evaluation payload for one or all zones."""
        if zone_id is not None:
            resolved_id = self.resolve_zone_id(zone_id)
            return self._serialize_zone(self.data.zones[resolved_id])
        return {
            "entry_id": self.entry.entry_id,
            "best_zone_id": self.data.best_zone_id,
            "best_zone_name": self.data.best_zone_name,
            "best_start": self.data.best_start.as_dict() if self.data.best_start else None,
            "active_sessions_count": self.data.active_sessions_count,
            "sessions": [
                {"entry_id": self.entry.entry_id, **s.as_dict()} for s in self.data.sessions
            ],
            "zones": [self._serialize_zone(z) for z in self.data.zones.values()],
        }

    def build_history_payload(self, zone_id: str | None = None) -> dict[str, Any]:
        """Return the finished loads of one or all zones, and how right their estimates were."""
        resolved_id = self.resolve_zone_id(zone_id) if zone_id is not None else None
        return {
            "loads": [
                {
                    "entry_id": self.entry.entry_id,
                    "seemed_dry_after_hours": None,  # Unknown before AirDry 1.8
                    **load,
                    "estimate_error_hours": round(error, 1) if error is not None else None,
                }
                for load in self.history.loads
                if resolved_id in (None, load["zone_id"])
                for error in [estimate_error_hours(load)]
            ],
            "zones": [
                {
                    "entry_id": self.entry.entry_id,
                    "zone_id": sub.subentry_id,
                    "zone_name": sub.title,
                    "estimate_accuracy": accuracy.as_dict() if accuracy else None,
                }
                for sub in self._zone_subentries()
                if resolved_id in (None, sub.subentry_id)
                for accuracy in [zone_accuracy(self.history.loads, sub.subentry_id)]
            ],
        }
