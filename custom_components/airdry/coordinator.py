"""DataUpdateCoordinator and runtime orchestration for AirDry."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .advisor import (
    AdviceResult,
    RecommendedAction,
    evaluate_indoor_advice,
    evaluate_outdoor_advice,
)
from .const import (
    ACTION_AC_DRY,
    ACTION_AC_HEAT,
    ACTION_DEHUMIDIFIER_ON,
    ACTION_FAN_ON,
    ACTION_HEATING_OFF,
    ACTION_HEATING_UP,
    ACTION_MANUAL_BOOST_ON,
    CONF_AC_ENTITY,
    CONF_AREA_ID,
    CONF_AUTO_CALIBRATION,
    CONF_CALIBRATION_FACTOR,
    CONF_DEFAULT_LOAD_TYPE,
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
    DEFAULT_TARGET_HEATING_TEMP,
    DEFAULT_UPDATE_INTERVAL,
    DEFAULT_WIND_GUST_THRESHOLD,
    DOMAIN,
    EVENT_ADVICE_CHANGED,
    EVENT_ESTIMATED_DRY,
    EVENT_RAIN_ALERT,
    EVENT_SESSION_FINISHED,
    EVENT_SESSION_STARTED,
    FEEDBACK_NONE,
    FORECAST_CACHE_TTL_MINUTES,
    FORECAST_MAX_AGE_HOURS,
    LOAD_NORMAL,
    LOAD_TYPES,
    MAX_AUTO_CALIBRATION_FACTOR,
    MAX_CALIBRATION_FACTOR,
    MAX_DELTA_MINUTES,
    MAX_SESSIONS_PER_ZONE,
    MIN_AUTO_CALIBRATION_FACTOR,
    MIN_CALIBRATION_FACTOR,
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
from .physics import (
    TOTAL_EFFECTIVE_UNITS,
    HourlyForecastPoint,
    IndoorConditions,
    MoveAlternative,
    OutdoorConditions,
    OutdoorSimulationResult,
    Psychrometrics,
    SessionState,
    WeeklyScheduleBlocks,
    ZoneSpec,
    advance_session,
    build_indoor_schedule_from_conditions,
    build_outdoor_schedule,
    clamp,
    compute_calibration_update,
    compute_indoor_rate,
    compute_move_alternative_indoor,
    compute_move_alternative_outdoor,
    compute_psychrometrics,
    correct_load_type,
    estimate_indoor_schedule_hours,
    load_factor_for,
    ready_at,
    remaining_effective_units,
    simulate_outdoor_drying,
    upcoming_forecast,
)
from .storage import AirDryStore
from .units import celsius_to_climate, climate_to_celsius, sensor_value, weather_value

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


@dataclass(slots=True)
class ZoneRuntimeData:
    """Computed live snapshot for a single drying zone."""

    spec: ZoneSpec
    subentry: ConfigSubentry
    suggested_area: str | None
    status: str
    load_type: str
    next_load_type: str
    session_active: bool
    active_loads_count: int
    sessions: list[SessionRuntimeData]
    started_at: datetime | None
    progress_pct: float
    estimate_normal_hours: float
    time_remaining_hours: float | None
    estimated_ready: datetime | None
    psychrometrics: Psychrometrics
    outdoor_ah_gm3: float | None
    delta_ah_gm3: float | None
    advice: AdviceResult
    rain_expected_at: datetime | None
    rain_probability: int
    max_wind_gust_kmh: float | None
    exceeds_48h: bool
    rate_pct_h: float
    manual_boost: bool
    has_manual_boost: bool
    manual_calibration_factor: float
    auto_calibration_factor: float
    auto_calibration_samples: int
    effective_calibration_factor: float
    available: bool
    estimate_normal_boost_hours: float | None = None
    time_remaining_boost_hours: float | None = None
    estimated_ready_boost: datetime | None = None


@dataclass(slots=True)
class AirDryData:
    """Coordinator snapshot for the entire AirDry hub."""

    zones: dict[str, ZoneRuntimeData]
    best_zone_id: str | None
    best_zone_name: str | None
    active_sessions_count: int
    sessions: list[SessionRuntimeData]
    outdoor_conditions: OutdoorConditions


def _elapsed_hours(session: SessionState, now: datetime) -> float:
    return round(max(0.0, (now - session.started_at).total_seconds() / 3600.0), 2)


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
        self._last_passive_save: datetime | None = None
        self._update_lock = asyncio.Lock()
        # Per zone with readings: drying rate, and whether loads are getting wet
        self._zone_rates: dict[str, tuple[float, bool]] = {}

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

    def _tracked_entities(self) -> set[str]:
        entities: set[str] = set()
        for key in (
            CONF_WEATHER_ENTITY,
            CONF_FALLBACK_WEATHER_ENTITY,
            CONF_OUTDOOR_TEMP_SENSOR,
            CONF_OUTDOOR_HUMIDITY_SENSOR,
            CONF_HEATING_SCHEDULE_ENTITY,
        ):
            val = self.entry.data.get(key)
            if val:
                entities.add(str(val))
        for sub in self._zone_subentries():
            data = sub.data
            for single_key in (
                CONF_TEMP_SENSOR,
                CONF_HUMIDITY_SENSOR,
                CONF_AC_ENTITY,
                CONF_DEHUMIDIFIER_ENTITY,
            ):
                val = data.get(single_key)
                if val:
                    entities.add(str(val))
            for list_key in (CONF_WINDOW_SENSORS, CONF_HEATER_ENTITIES, CONF_FAN_ENTITIES):
                for ent in data.get(list_key) or []:
                    if ent:
                        entities.add(str(ent))
        return entities

    async def async_initialize(self) -> None:
        """Load persisted store data and attach state listeners."""
        await self.store.async_load()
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

        points = await self._async_request_hourly_forecast(weather_entity)
        if points:
            self._forecast_cache[weather_entity] = (now, points)
        elif cached is not None and (now - cached[0]) < timedelta(hours=FORECAST_MAX_AGE_HOURS):
            points = cached[1]
        return upcoming_forecast(points, now)

    async def _async_request_hourly_forecast(
        self, weather_entity: str
    ) -> list[HourlyForecastPoint]:
        """Request a new forecast; return an empty list if there is none."""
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

        state = self.hass.states.get(weather_entity)
        entity_attributes = state.attributes if state else {}

        points: list[HourlyForecastPoint] = []
        for row in raw_list[:48]:
            if not isinstance(row, dict):
                continue
            dt_raw = row.get("datetime")
            dt_obj = dt_util.parse_datetime(str(dt_raw)) if dt_raw else None
            if dt_obj is None:
                continue
            temp_c = weather_value(self.hass, entity_attributes, row, "temperature")
            if temp_c is None:
                continue
            points.append(
                HourlyForecastPoint(
                    dt=dt_util.as_utc(dt_obj),
                    temp_c=temp_c,
                    rh_pct=weather_value(self.hass, entity_attributes, row, "humidity"),
                    wind_kmh=weather_value(self.hass, entity_attributes, row, "wind_speed") or 0.0,
                    wind_gust_kmh=weather_value(
                        self.hass, entity_attributes, row, "wind_gust_speed"
                    ),
                    uv_index=weather_value(self.hass, entity_attributes, row, "uv_index"),
                    condition=str(row.get("condition") or ""),
                    precipitation_mm=weather_value(
                        self.hass, entity_attributes, row, "precipitation"
                    )
                    or 0.0,
                    precipitation_probability=weather_value(
                        self.hass, entity_attributes, row, "precipitation_probability"
                    )
                    or 0.0,
                )
            )
        return points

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

        sun_state = self.hass.states.get("sun.sun")
        sun_elev = (
            float(sun_state.attributes.get("elevation", 0.0))
            if sun_state and sun_state.attributes.get("elevation") is not None
            else 0.0
        )
        if forecast and forecast[0].uv_index is not None:
            uv_index = max(0.0, forecast[0].uv_index)
        else:
            uv_index = 2.0 if sun_elev > 15.0 else 0.0
        if sun_elev <= 0.0 and sun_state is not None:
            uv_index = 0.0

        return (
            OutdoorConditions(
                temp_c=temp_c,
                rh_pct=clamp(rh_pct, 1.0, 100.0),
                wind_kmh=max(0.0, wind_kmh),
                wind_gust_kmh=max(0.0, wind_gust_kmh),
                uv_index=uv_index,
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
        now = dt_util.utcnow()
        weather_id = self.entry.data.get(CONF_WEATHER_ENTITY)
        fallback_id = self.entry.data.get(CONF_FALLBACK_WEATHER_ENTITY)

        schedule_entity = self.entry.data.get(CONF_HEATING_SCHEDULE_ENTITY)
        try:
            forecast = await self._async_fetch_hourly_forecast(weather_id, now)
            if not forecast and fallback_id:
                forecast = await self._async_fetch_hourly_forecast(fallback_id, now)
            heating_weekly_blocks = await self._async_fetch_heating_schedule(schedule_entity, now)
        finally:
            self._force_forecast_refresh = False

        rain_threshold = int(self._option(CONF_RAIN_PROB_THRESHOLD, DEFAULT_RAIN_PROB_THRESHOLD))
        gust_threshold = float(self._option(CONF_WIND_GUST_THRESHOLD, DEFAULT_WIND_GUST_THRESHOLD))
        mold_threshold = float(self._option(CONF_MOLD_RH_THRESHOLD, DEFAULT_MOLD_RH_THRESHOLD))
        default_load = str(self._option(CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL))

        waiting_for_weather = bool(
            weather_id
            and not forecast
            and (now - self._started_at).total_seconds() < STARTUP_SENSOR_GRACE_SECONDS
        )
        any_waiting_startup = waiting_for_weather

        base_outdoor, base_available, _ = self._build_outdoor_conditions(forecast, now)
        base_outdoor_psy = compute_psychrometrics(base_outdoor.temp_c, base_outdoor.rh_pct)
        next_sunset = self._next_sunset()
        local_tz = dt_util.get_default_time_zone()

        heating_schedule_on = True
        heating_next_event: datetime | None = None
        if schedule_entity:
            sched_state = self.hass.states.get(schedule_entity)
            heating_schedule_on = sched_state is not None and sched_state.state == STATE_ON
            raw_next = sched_state.attributes.get("next_event") if sched_state else None
            if raw_next:
                parsed_next = dt_util.parse_datetime(str(raw_next))
                heating_next_event = dt_util.as_utc(parsed_next) if parsed_next else None

        subentries = self._zone_subentries()
        store_dirty = False
        important_dirty = False
        events_to_fire: list[tuple[str, dict[str, Any]]] = []
        all_session_runtimes: list[SessionRuntimeData] = []

        # First pass: evaluate all outdoor zones so indoor advice can compare against them
        outdoor_normal_hours: dict[str, tuple[str, float, bool]] = {}
        outdoor_sim_inputs: dict[str, tuple[ZoneSpec, OutdoorConditions]] = {}
        outdoor_results: dict[str, ZoneRuntimeData] = {}

        for sub in subentries:
            zone_type = str(sub.data.get(CONF_ZONE_TYPE, ZONE_TYPE_INDOOR))
            if zone_type not in OUTDOOR_ZONE_TYPES:
                continue

            manual_cal = float(
                sub.data.get(CONF_CALIBRATION_FACTOR, DEFAULT_CALIBRATION_FACTOR)
            )
            auto_cal, auto_samples = self._auto_calibration_info(sub.subentry_id)
            eff_cal = clamp(manual_cal * auto_cal, MIN_CALIBRATION_FACTOR, MAX_CALIBRATION_FACTOR)

            spec = ZoneSpec(
                zone_id=sub.subentry_id,
                name=sub.title,
                zone_type=zone_type,
                wind_exposure=str(sub.data.get(CONF_WIND_EXPOSURE, WIND_EXPOSED)),
                sun_exposure=str(sub.data.get(CONF_SUN_EXPOSURE, SUN_FULL)),
                calibration_factor=eff_cal,
            )
            zone_out, zone_available, waiting_sensor = self._build_outdoor_conditions(
                forecast,
                now,
                temp_override=sub.data.get(CONF_TEMP_SENSOR),
                hum_override=sub.data.get(CONF_HUMIDITY_SENSOR),
            )
            if waiting_sensor or waiting_for_weather:
                zone_available = False
                any_waiting_startup = True
            outdoor_sim_inputs[spec.zone_id] = (spec, zone_out)
            psy = compute_psychrometrics(zone_out.temp_c, zone_out.rh_pct)

            next_load_type = self.store.load_types.get(spec.zone_id, default_load)
            if next_load_type not in LOAD_TYPES:
                next_load_type = LOAD_NORMAL

            sim_normal = simulate_outdoor_drying(
                remaining_units_normal=TOTAL_EFFECTIVE_UNITS,
                current=zone_out,
                forecast=forecast,
                zone=spec,
                rain_prob_threshold=rain_threshold,
                now_dt=now,
            )

            self._set_zone_rate(
                spec.zone_id,
                zone_available,
                sim_normal.current_rate_pct_h,
                zone_out.is_raining and zone_type == ZONE_TYPE_OUTDOOR,
            )
            zone_sessions = self.store.sessions.get(spec.zone_id, [])
            session_runtimes: list[SessionRuntimeData] = []
            sim_for_attrs = sim_normal

            if zone_sessions:
                # Rain risk for any load outranks the load that takes longest
                zone_sim: tuple[OutdoorSimulationResult, AdviceResult] | None = None
                for session in zone_sessions:
                    if not session.session_id:
                        session.session_id = uuid4().hex[:8]
                        important_dirty = True
                    if self._credit_drying(session, spec.zone_id, now):
                        store_dirty = True
                    rem_units = remaining_effective_units(session.progress_pct) * load_factor_for(
                        session.load_type
                    )
                    sim_sess = simulate_outdoor_drying(
                        remaining_units_normal=rem_units,
                        current=zone_out,
                        forecast=forecast,
                        zone=spec,
                        rain_prob_threshold=rain_threshold,
                        now_dt=now,
                    )
                    s_ready = ready_at(now, sim_sess.hours)
                    s_after_sunset = next_sunset is not None and (
                        s_ready is None or s_ready > next_sunset
                    )
                    s_advice = evaluate_outdoor_advice(
                        zone_out,
                        psy,
                        sim_sess,
                        zone_type=zone_type,
                        wind_gust_threshold_kmh=gust_threshold,
                        finishes_after_sunset=s_after_sunset,
                    )
                    if s_advice.rain_risk and zone_type == ZONE_TYPE_OUTDOOR:
                        s_status = STATUS_RAIN_ALERT
                    elif session.progress_pct >= 100.0:
                        s_status = STATUS_DRY
                    else:
                        s_status = STATUS_DRYING

                    if zone_available and session.progress_pct >= 100.0 and not session.dry_event_sent:
                        session.dry_event_sent = True
                        important_dirty = True
                        events_to_fire.append(
                            (
                                EVENT_ESTIMATED_DRY,
                                {
                                    "entry_id": self.entry.entry_id,
                                    "session_id": session.session_id,
                                    "label": session.label,
                                    "zone_id": spec.zone_id,
                                    "zone_name": spec.name,
                                    "load_type": session.load_type,
                                },
                            )
                        )

                    rain_imminent = zone_out.is_raining or (
                        sim_sess.first_rain_in_hours is not None
                        and sim_sess.first_rain_in_hours <= 2
                    )
                    if s_advice.rain_risk and rain_imminent:
                        session.rain_clear_since = None
                    elif zone_available and session.rain_alert_sent:
                        # Alert again for later rain, but not for every shower or
                        # forecast change in the same wet spell
                        if session.rain_clear_since is None:
                            session.rain_clear_since = now
                        elif now - session.rain_clear_since >= timedelta(
                            minutes=RAIN_ALERT_REARM_MINUTES
                        ):
                            session.rain_clear_since = None
                            session.rain_alert_sent = False
                            important_dirty = True
                    if (
                        zone_available
                        and s_advice.rain_risk
                        and rain_imminent
                        and not session.rain_alert_sent
                    ):
                        session.rain_alert_sent = True
                        important_dirty = True
                        events_to_fire.append(
                            (
                                EVENT_RAIN_ALERT,
                                {
                                    "entry_id": self.entry.entry_id,
                                    "session_id": session.session_id,
                                    "label": session.label,
                                    "zone_id": spec.zone_id,
                                    "zone_name": spec.name,
                                    "raining_now": zone_out.is_raining,
                                    "rain_expected_at": (
                                        sim_sess.first_rain_at.isoformat()
                                        if sim_sess.first_rain_at
                                        else None
                                    ),
                                    "rain_probability": sim_sess.first_rain_prob,
                                },
                            )
                        )

                    if zone_available and session.last_primary_advice != s_advice.primary_code:
                        prev = session.last_primary_advice
                        session.last_primary_advice = s_advice.primary_code
                        important_dirty = True
                        if prev is not None:
                            events_to_fire.append(
                                (
                                    EVENT_ADVICE_CHANGED,
                                    {
                                        "entry_id": self.entry.entry_id,
                                        "session_id": session.session_id,
                                        "label": session.label,
                                        "zone_id": spec.zone_id,
                                        "zone_name": spec.name,
                                        "previous_advice": prev,
                                        "primary_advice": s_advice.primary_code,
                                    },
                                )
                            )

                    rt = SessionRuntimeData(
                        session_id=session.session_id,
                        zone_id=spec.zone_id,
                        zone_name=spec.name,
                        label=session.label,
                        load_type=session.load_type,
                        status=s_status,
                        started_at=session.started_at,
                        progress_pct=round(session.progress_pct, 1),
                        delivered_units=round(session.delivered_units, 1),
                        time_remaining_hours=round(sim_sess.hours, 1),
                        estimated_ready=s_ready if session.progress_pct < 100.0 else None,
                        available=zone_available,
                    )
                    session_runtimes.append(rt)
                    if zone_sim is None or (s_advice.rain_risk, sim_sess.hours) > (
                        zone_sim[1].rain_risk,
                        zone_sim[0].hours,
                    ):
                        zone_sim = (sim_sess, s_advice)

                assert zone_sim is not None
                sim_for_attrs, advice = zone_sim
                all_session_runtimes.extend(session_runtimes)
                progress_pct = min(s.progress_pct for s in session_runtimes)
                time_remaining = max(s.time_remaining_hours for s in session_runtimes)
                estimated_ready = _all_ready_at(session_runtimes)
                started_at = min(s.started_at for s in session_runtimes)
                load_type = (
                    session_runtimes[0].load_type
                    if len(session_runtimes) == 1
                    else max(session_runtimes, key=lambda s: s.time_remaining_hours).load_type
                )
                if advice.rain_risk and zone_type == ZONE_TYPE_OUTDOOR:
                    status = STATUS_RAIN_ALERT
                elif all(s.status == STATUS_DRY for s in session_runtimes):
                    status = STATUS_DRY
                else:
                    status = STATUS_DRYING
            else:
                load_type = next_load_type
                progress_pct = 0.0
                time_remaining = None
                estimated_ready = None
                started_at = None
                finishes_after_sunset = (
                    next_sunset is not None
                    and (now + timedelta(hours=sim_normal.hours)) > next_sunset
                )
                advice = evaluate_outdoor_advice(
                    zone_out,
                    psy,
                    sim_normal,
                    zone_type=zone_type,
                    wind_gust_threshold_kmh=gust_threshold,
                    finishes_after_sunset=finishes_after_sunset,
                )
                status = STATUS_IDLE

            rain_soon_flag = not zone_out.is_raining and sim_for_attrs.rain_expected
            if zone_available:
                outdoor_normal_hours[spec.zone_id] = (
                    spec.name,
                    sim_normal.hours,
                    zone_out.is_raining or (rain_soon_flag and zone_type == ZONE_TYPE_OUTDOOR),
                )
            else:
                advice = _without_advice(advice)
            outdoor_results[spec.zone_id] = ZoneRuntimeData(
                spec=spec,
                subentry=sub,
                suggested_area=self._area_name_for(sub.data.get(CONF_AREA_ID)),
                status=status,
                load_type=load_type,
                next_load_type=next_load_type,
                session_active=bool(session_runtimes),
                active_loads_count=len(session_runtimes),
                sessions=session_runtimes,
                started_at=started_at,
                progress_pct=round(progress_pct, 1),
                estimate_normal_hours=round(sim_normal.hours, 1),
                time_remaining_hours=(
                    round(time_remaining, 1) if time_remaining is not None else None
                ),
                estimated_ready=estimated_ready,
                psychrometrics=psy,
                outdoor_ah_gm3=round(psy.absolute_humidity_gm3, 1),
                delta_ah_gm3=0.0,
                advice=advice,
                rain_expected_at=sim_for_attrs.first_rain_at if rain_soon_flag else None,
                rain_probability=sim_for_attrs.first_rain_prob if rain_soon_flag else 0,
                max_wind_gust_kmh=round(sim_for_attrs.max_wind_gust_kmh, 1),
                exceeds_48h=sim_for_attrs.exceeds_48h,
                rate_pct_h=round(sim_normal.current_rate_pct_h, 2),
                manual_boost=False,
                has_manual_boost=False,
                manual_calibration_factor=round(manual_cal, 3),
                auto_calibration_factor=round(auto_cal, 3),
                auto_calibration_samples=auto_samples,
                effective_calibration_factor=round(eff_cal, 3),
                available=zone_available,
            )

        best_safe_outdoor: tuple[str, float] | None = None
        for name, hrs, has_rain in outdoor_normal_hours.values():
            if has_rain:
                continue
            if best_safe_outdoor is None or hrs < best_safe_outdoor[1]:
                best_safe_outdoor = (name, hrs)

        # Second pass: evaluate indoor zones
        all_zones: dict[str, ZoneRuntimeData] = dict(outdoor_results)
        indoor_meta: dict[
            str,
            tuple[
                ZoneSpec,
                float,
                bool,
                IndoorConditions,
                IndoorConditions | None,
                list[tuple[datetime, float, float, bool]],
                list[tuple[datetime, float, float, bool]] | None,
            ],
        ] = {}

        for sub in subentries:
            zone_type = str(sub.data.get(CONF_ZONE_TYPE, ZONE_TYPE_INDOOR))
            if zone_type != ZONE_TYPE_INDOOR:
                continue

            manual_cal = float(
                sub.data.get(CONF_CALIBRATION_FACTOR, DEFAULT_CALIBRATION_FACTOR)
            )
            auto_cal, auto_samples = self._auto_calibration_info(sub.subentry_id)
            eff_cal = clamp(manual_cal * auto_cal, MIN_CALIBRATION_FACTOR, MAX_CALIBRATION_FACTOR)

            spec = ZoneSpec(
                zone_id=sub.subentry_id,
                name=sub.title,
                zone_type=zone_type,
                calibration_factor=eff_cal,
            )
            temp_c, wait_in_t = self._read_float_cached(sub.data.get(CONF_TEMP_SENSOR), now)
            rh_pct, wait_in_h = self._read_float_cached(sub.data.get(CONF_HUMIDITY_SENSOR), now)
            if wait_in_t or wait_in_h:
                any_waiting_startup = True
            available = temp_c is not None and rh_pct is not None
            temp_val = temp_c if temp_c is not None else 20.0
            rh_val = clamp(rh_pct if rh_pct is not None else 55.0, 1.0, 100.0)

            window_sensors = list(sub.data.get(CONF_WINDOW_SENSORS) or [])
            window_open = any(
                (st := self.hass.states.get(eid)) is not None and st.state == STATE_ON
                for eid in window_sensors
            )

            heater_entities = list(sub.data.get(CONF_HEATER_ENTITIES) or [])
            heater_active = False
            heater_target_temp: float | None = None
            primary_heater = heater_entities[0] if heater_entities else None
            for hid in heater_entities:
                hst = self.hass.states.get(hid)
                if hst is None or hst.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                    continue
                target_c = climate_to_celsius(self.hass, hst.attributes.get("temperature"))
                if heater_target_temp is None and target_c is not None:
                    heater_target_temp = target_c
                if hst.state in ("heat", "auto") and (
                    target_c is None or target_c >= temp_val + 0.5
                ):
                    heater_active = True

            dehum_entity = sub.data.get(CONF_DEHUMIDIFIER_ENTITY)
            dehum_state = self.hass.states.get(dehum_entity) if dehum_entity else None
            dehum_active = dehum_state is not None and dehum_state.state == STATE_ON

            ac_entity = sub.data.get(CONF_AC_ENTITY)
            ac_state = self.hass.states.get(ac_entity) if ac_entity else None
            ac_mode = (
                ac_state.state
                if ac_state and ac_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
                else "off"
            )

            fan_entities = list(sub.data.get(CONF_FAN_ENTITIES) or [])
            fan_active = any(
                (st := self.hass.states.get(eid)) is not None and st.state == STATE_ON
                for eid in fan_entities
            )
            primary_fan = fan_entities[0] if fan_entities else None

            has_manual_boost = bool(sub.data.get(CONF_HAS_MANUAL_BOOST, False))
            manual_boost = (
                self.store.manual_boosts.get(spec.zone_id, False)
                if has_manual_boost
                else False
            )

            room_psy = compute_psychrometrics(temp_val, rh_val)
            # Without outdoor readings assume outdoor air like the room's, which
            # neither favors nor discourages opening a window
            outdoor_ah = (
                base_outdoor_psy.absolute_humidity_gm3
                if base_available
                else room_psy.absolute_humidity_gm3
            )
            indoor_cond = IndoorConditions(
                temp_c=temp_val,
                rh_pct=rh_val,
                outdoor_ah_gm3=outdoor_ah,
                window_open=window_open,
                heater_active=heater_active,
                heating_schedule_on=heating_schedule_on,
                dehumidifier_active=dehum_active,
                ac_mode=ac_mode,
                fan_active=fan_active,
                manual_boost_active=manual_boost,
            )
            rate = compute_indoor_rate(indoor_cond, spec.calibration_factor)
            indoor_sched = build_indoor_schedule_from_conditions(
                cond=indoor_cond,
                calibration_factor=spec.calibration_factor,
                now_dt=now,
                local_tz=local_tz,
                weekly_blocks=heating_weekly_blocks,
                next_event=heating_next_event,
            )
            est_normal = estimate_indoor_schedule_hours(TOTAL_EFFECTIVE_UNITS, indoor_sched)

            boost_cond: IndoorConditions | None = None
            boost_sched: list[tuple[datetime, float, float, bool]] | None = None
            est_normal_boost: float | None = None
            if (
                available
                and not (manual_boost or fan_active or ac_mode != "off" or dehum_active)
                and (has_manual_boost or bool(fan_entities) or bool(ac_entity) or bool(dehum_entity))
            ):
                if dehum_entity:
                    boost_cond = replace(indoor_cond, dehumidifier_active=True)
                elif ac_entity:
                    boost_cond = replace(indoor_cond, ac_mode="dry" if temp_val >= 20.0 else "heat")
                else:
                    boost_cond = replace(indoor_cond, manual_boost_active=True)
                boost_sched = build_indoor_schedule_from_conditions(
                    cond=boost_cond,
                    calibration_factor=spec.calibration_factor,
                    now_dt=now,
                    local_tz=local_tz,
                    weekly_blocks=heating_weekly_blocks,
                    next_event=heating_next_event,
                )
                est_normal_boost = round(
                    estimate_indoor_schedule_hours(TOTAL_EFFECTIVE_UNITS, boost_sched), 1
                )

            indoor_meta[spec.zone_id] = (
                spec,
                rate,
                available,
                indoor_cond,
                boost_cond,
                indoor_sched,
                boost_sched,
            )

            next_load_type = self.store.load_types.get(spec.zone_id, default_load)
            if next_load_type not in LOAD_TYPES:
                next_load_type = LOAD_NORMAL

            self._set_zone_rate(spec.zone_id, available, rate, False)
            zone_sessions = self.store.sessions.get(spec.zone_id, [])
            session_runtimes: list[SessionRuntimeData] = []

            if zone_sessions:
                for session in zone_sessions:
                    if not session.session_id:
                        session.session_id = uuid4().hex[:8]
                        important_dirty = True
                    if self._credit_drying(session, spec.zone_id, now):
                        store_dirty = True
                    rem_units = remaining_effective_units(session.progress_pct) * load_factor_for(
                        session.load_type
                    )
                    s_remaining = estimate_indoor_schedule_hours(rem_units, indoor_sched)
                    s_ready = ready_at(now, s_remaining)
                    s_rem_boost: float | None = None
                    s_ready_boost: datetime | None = None
                    if boost_sched is not None and session.progress_pct < 100.0:
                        s_rem_boost_raw = estimate_indoor_schedule_hours(rem_units, boost_sched)
                        s_rem_boost = round(s_rem_boost_raw, 1)
                        s_ready_boost = ready_at(now, s_rem_boost_raw)
                    s_status = STATUS_DRY if session.progress_pct >= 100.0 else STATUS_DRYING

                    if session.progress_pct >= 100.0 and not session.dry_event_sent:
                        session.dry_event_sent = True
                        important_dirty = True
                        events_to_fire.append(
                            (
                                EVENT_ESTIMATED_DRY,
                                {
                                    "entry_id": self.entry.entry_id,
                                    "session_id": session.session_id,
                                    "label": session.label,
                                    "zone_id": spec.zone_id,
                                    "zone_name": spec.name,
                                    "load_type": session.load_type,
                                },
                            )
                        )

                    session_runtimes.append(
                        SessionRuntimeData(
                            session_id=session.session_id,
                            zone_id=spec.zone_id,
                            zone_name=spec.name,
                            label=session.label,
                            load_type=session.load_type,
                            status=s_status,
                            started_at=session.started_at,
                            progress_pct=round(session.progress_pct, 1),
                            delivered_units=round(session.delivered_units, 1),
                            time_remaining_hours=round(s_remaining, 1),
                            estimated_ready=s_ready if session.progress_pct < 100.0 else None,
                            time_remaining_boost_hours=s_rem_boost,
                            estimated_ready_boost=s_ready_boost,
                            available=available,
                        )
                    )

                all_session_runtimes.extend(session_runtimes)
                progress_pct = min(s.progress_pct for s in session_runtimes)
                longest_rt = max(session_runtimes, key=lambda s: s.time_remaining_hours)
                time_remaining = longest_rt.time_remaining_hours
                time_remaining_boost = longest_rt.time_remaining_boost_hours
                estimated_ready_boost = longest_rt.estimated_ready_boost
                estimated_ready = _all_ready_at(session_runtimes)
                started_at = min(s.started_at for s in session_runtimes)
                load_type = (
                    session_runtimes[0].load_type
                    if len(session_runtimes) == 1
                    else longest_rt.load_type
                )
                status = (
                    STATUS_DRY
                    if all(s.status == STATUS_DRY for s in session_runtimes)
                    else STATUS_DRYING
                )
                eval_hours = time_remaining
            else:
                load_type = next_load_type
                progress_pct = 0.0
                time_remaining = None
                time_remaining_boost = None
                estimated_ready = None
                estimated_ready_boost = None
                started_at = None
                status = STATUS_IDLE
                eval_hours = est_normal

            advice = evaluate_indoor_advice(
                indoor_cond,
                room_psy,
                outdoor_temp_c=base_outdoor.temp_c if base_available else temp_val,
                outdoor_is_raining=base_outdoor.is_raining,
                has_dehumidifier=bool(dehum_entity),
                dehumidifier_entity=dehum_entity,
                has_ac=bool(ac_entity),
                ac_entity=ac_entity,
                has_fan=bool(fan_entities),
                fan_entity=primary_fan,
                has_heater=bool(heater_entities),
                heater_entity=primary_heater,
                has_manual_boost=has_manual_boost,
                manual_boost_entity=None,
                has_heating_schedule=bool(schedule_entity),
                heater_target_temp=heater_target_temp,
                mold_rh_threshold=mold_threshold,
                estimated_hours=eval_hours,
                best_outdoor_hours=best_safe_outdoor[1] if best_safe_outdoor else None,
                best_outdoor_name=best_safe_outdoor[0] if best_safe_outdoor else None,
            )

            if not available:
                advice = _without_advice(advice)

            for session in zone_sessions:
                if available and session.last_primary_advice != advice.primary_code:
                    prev = session.last_primary_advice
                    session.last_primary_advice = advice.primary_code
                    important_dirty = True
                    if prev is not None:
                        events_to_fire.append(
                            (
                                EVENT_ADVICE_CHANGED,
                                {
                                    "entry_id": self.entry.entry_id,
                                    "session_id": session.session_id,
                                    "label": session.label,
                                    "zone_id": spec.zone_id,
                                    "zone_name": spec.name,
                                    "previous_advice": prev,
                                    "primary_advice": advice.primary_code,
                                },
                            )
                        )

            all_zones[spec.zone_id] = ZoneRuntimeData(
                spec=spec,
                subentry=sub,
                suggested_area=self._area_name_for(sub.data.get(CONF_AREA_ID)),
                status=status,
                load_type=load_type,
                next_load_type=next_load_type,
                session_active=bool(session_runtimes),
                active_loads_count=len(session_runtimes),
                sessions=session_runtimes,
                started_at=started_at,
                progress_pct=round(progress_pct, 1),
                estimate_normal_hours=round(est_normal, 1),
                time_remaining_hours=(
                    round(time_remaining, 1) if time_remaining is not None else None
                ),
                estimated_ready=estimated_ready,
                psychrometrics=room_psy,
                outdoor_ah_gm3=round(outdoor_ah, 1) if base_available else None,
                delta_ah_gm3=(
                    round(room_psy.absolute_humidity_gm3 - outdoor_ah, 1)
                    if base_available
                    else None
                ),
                advice=advice,
                rain_expected_at=None,
                rain_probability=0,
                max_wind_gust_kmh=None,
                exceeds_48h=False,
                rate_pct_h=round(rate, 2),
                manual_boost=manual_boost,
                has_manual_boost=has_manual_boost,
                manual_calibration_factor=round(manual_cal, 3),
                auto_calibration_factor=round(auto_cal, 3),
                auto_calibration_samples=auto_samples,
                effective_calibration_factor=round(eff_cal, 3),
                available=available,
                estimate_normal_boost_hours=est_normal_boost,
                time_remaining_boost_hours=time_remaining_boost,
                estimated_ready_boost=estimated_ready_boost,
            )

        if important_dirty or (
            store_dirty
            and (
                self._last_passive_save is None
                or (now - self._last_passive_save) >= timedelta(minutes=PASSIVE_SAVE_INTERVAL_MINUTES)
            )
        ):
            await self.store.async_save()
            self._last_passive_save = now

        for event_name, payload in events_to_fire:
            self.hass.bus.async_fire(event_name, payload)

        # Third pass: compute per-load move alternatives and optimal move timing across all other zones
        for sess_rt in all_session_runtimes:
            if sess_rt.progress_pct >= 100.0 or not sess_rt.available:
                sess_rt.move_alternatives = []
                continue
            src_outdoor_sched = None
            src_open_air = False
            src_indoor_rate: float | None = None
            src_indoor_cond: IndoorConditions | None = None
            src_indoor_spec: ZoneSpec | None = None
            src_indoor_sched = None
            if sess_rt.zone_id in outdoor_sim_inputs:
                src_spec, src_out = outdoor_sim_inputs[sess_rt.zone_id]
                src_outdoor_sched = build_outdoor_schedule(
                    src_out, forecast, src_spec, rain_threshold, now
                )
                src_open_air = src_spec.zone_type == ZONE_TYPE_OUTDOOR
            elif sess_rt.zone_id in indoor_meta:
                src_indoor_spec, src_indoor_rate, _, src_indoor_cond, _, src_indoor_sched, _ = (
                    indoor_meta[sess_rt.zone_id]
                )

            alts: list[MoveAlternative] = []
            for dst_id, (dst_spec, dst_out) in outdoor_sim_inputs.items():
                if dst_id == sess_rt.zone_id or not outdoor_results[dst_id].available:
                    continue
                eff_src_out_sched = src_outdoor_sched
                if eff_src_out_sched is None and src_indoor_cond is not None and src_indoor_spec is not None:
                    dst_out_sched = build_outdoor_schedule(
                        dst_out, forecast, dst_spec, rain_threshold, now
                    )
                    eff_src_out_sched = build_indoor_schedule_from_conditions(
                        cond=src_indoor_cond,
                        calibration_factor=src_indoor_spec.calibration_factor,
                        now_dt=now,
                        template_schedule=dst_out_sched,
                        local_tz=local_tz,
                        weekly_blocks=heating_weekly_blocks,
                        next_event=heating_next_event,
                    )
                alts.append(
                    compute_move_alternative_outdoor(
                        dst_spec=dst_spec,
                        dst_current=dst_out,
                        forecast=forecast,
                        progress_pct=sess_rt.progress_pct,
                        load_type=sess_rt.load_type,
                        current_remaining_hours=sess_rt.time_remaining_hours,
                        rain_prob_threshold=rain_threshold,
                        now_dt=now,
                        src_schedule=eff_src_out_sched,
                        src_open_air=src_open_air,
                        src_indoor_rate=src_indoor_rate,
                    )
                )
            for dst_id, (
                dst_spec,
                dst_rate,
                dst_avail,
                dst_cond,
                _dst_boost_cond,
                dst_full_sched,
                dst_boost_sched,
            ) in indoor_meta.items():
                if dst_id == sess_rt.zone_id or not dst_avail:
                    continue
                if src_outdoor_sched is not None:
                    eff_in_src_sched = src_outdoor_sched
                    eff_dst_sched = build_indoor_schedule_from_conditions(
                        cond=dst_cond,
                        calibration_factor=dst_spec.calibration_factor,
                        now_dt=now,
                        template_schedule=src_outdoor_sched,
                        local_tz=local_tz,
                        weekly_blocks=heating_weekly_blocks,
                        next_event=heating_next_event,
                    )
                else:
                    eff_in_src_sched = src_indoor_sched
                    eff_dst_sched = dst_full_sched
                alts.append(
                    compute_move_alternative_indoor(
                        dst_spec=dst_spec,
                        dst_rate_pct_h=dst_rate,
                        progress_pct=sess_rt.progress_pct,
                        load_type=sess_rt.load_type,
                        current_remaining_hours=sess_rt.time_remaining_hours,
                        now_dt=now,
                        src_schedule=eff_in_src_sched,
                        src_open_air=src_open_air,
                        dst_schedule=eff_dst_sched,
                        dst_boost_schedule=dst_boost_sched,
                    )
                )
            alts.sort(key=lambda a: (a.rain_risk, a.time_remaining_hours))
            sess_rt.move_alternatives = alts

        if any_waiting_startup:
            self._schedule_startup_retry()

        all_session_runtimes.sort(key=lambda s: s.started_at)
        best_zone = select_best_zone(all_zones.values())
        return AirDryData(
            zones=all_zones,
            best_zone_id=best_zone.spec.zone_id if best_zone else None,
            best_zone_name=best_zone.spec.name if best_zone else None,
            active_sessions_count=len(all_session_runtimes),
            sessions=all_session_runtimes,
            outdoor_conditions=base_outdoor,
        )

    def resolve_zone_id(self, zone_ref: str) -> str:
        """Resolve a zone subentry_id or case-insensitive zone name."""
        ref = zone_ref.strip()
        if ref in self.entry.subentries:
            return ref
        ref_lower = ref.lower()
        for sub in self._zone_subentries():
            if sub.title.lower() == ref_lower:
                return sub.subentry_id
        raise ServiceValidationError(f"Unknown AirDry zone: {zone_ref}")

    def find_session(self, session_id: str) -> tuple[str, SessionState]:
        """Locate an active drying session by session_id across all zones."""
        sid = session_id.strip()
        for zone_id, zone_sessions in self.store.sessions.items():
            for session in zone_sessions:
                if session.session_id == sid:
                    return zone_id, session
        raise ServiceValidationError(f"Unknown AirDry session_id: {session_id}")

    def _save_now_marker(self) -> None:
        self._last_passive_save = dt_util.utcnow()

    async def async_start_drying(
        self,
        zone_id: str,
        load_type: str | None = None,
        initial_progress: float = 0.0,
        label: str | None = None,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        """Start a new drying load in a zone (supports multiple concurrent loads per zone)."""
        resolved_id = self.resolve_zone_id(zone_id)
        default_load = str(self._option(CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL))
        chosen_load = load_type or self.store.load_types.get(resolved_id, default_load)
        if chosen_load not in LOAD_TYPES:
            raise ServiceValidationError(f"Invalid load_type: {chosen_load}")

        existing = list(self.store.sessions.get(resolved_id, []))
        replaced: list[SessionState] = []
        if replace_existing:
            existing, replaced = [], existing
        elif len(existing) >= MAX_SESSIONS_PER_ZONE:
            raise ServiceValidationError(
                f"Maximum concurrent loads ({MAX_SESSIONS_PER_ZONE}) reached for zone {zone_id}"
            )

        now = dt_util.utcnow()
        init_p = clamp(float(initial_progress), 0.0, 100.0)
        initial_units = max(0.0, TOTAL_EFFECTIVE_UNITS - remaining_effective_units(init_p))
        new_session = SessionState(
            session_id=uuid4().hex[:8],
            label=str(label).strip() if label else None,
            started_at=now,
            load_type=chosen_load,
            progress_pct=init_p,
            initial_units=initial_units,
            delivered_units=initial_units,
            last_tick_at=now,
        )
        for session in replaced:
            self._credit_drying(session, resolved_id, now)
        existing.append(new_session)
        self.store.load_types[resolved_id] = chosen_load
        self.store.sessions[resolved_id] = existing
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
            src_id, session = self.find_session(session_id)
            if from_zone is not None and self.resolve_zone_id(from_zone) != src_id:
                raise ServiceValidationError(
                    f"Session {session_id} is not in zone {from_zone}"
                )
        elif from_zone:
            src_id = self.resolve_zone_id(from_zone)
            src_list = self.store.sessions.get(src_id, [])
            if not src_list:
                raise ServiceValidationError(f"No active drying session in zone: {from_zone}")
            session = src_list[0]
        else:
            raise ServiceValidationError("Either from_zone or session_id is required")

        if src_id == dst_id:
            zone = self.data.zones[dst_id]
            sess_rt = next(
                (s.as_dict() for s in zone.sessions if s.session_id == session.session_id),
                None,
            )
            return {**self.build_evaluation_payload(dst_id), "session": sess_rt}

        dst_list = list(self.store.sessions.get(dst_id, []))
        if len(dst_list) >= MAX_SESSIONS_PER_ZONE:
            raise ServiceValidationError(
                f"Maximum concurrent loads ({MAX_SESSIONS_PER_ZONE}) reached for zone {to_zone}"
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
    ) -> dict[str, Any]:
        """Correct the type or label of an active load. An empty label removes it."""
        if session_id:
            resolved_id, session = self.find_session(session_id)
            if zone_id is not None and self.resolve_zone_id(zone_id) != resolved_id:
                raise ServiceValidationError(f"Session {session_id} is not in zone {zone_id}")
        elif zone_id:
            resolved_id = self.resolve_zone_id(zone_id)
            zone_sessions = self.store.sessions.get(resolved_id, [])
            if not zone_sessions:
                raise ServiceValidationError(f"No active drying session in zone: {zone_id}")
            if len(zone_sessions) > 1:
                raise ServiceValidationError(
                    f"Zone {zone_id} has several loads, so session_id is required"
                )
            session = zone_sessions[0]
        else:
            raise ServiceValidationError("Either zone or session_id is required")

        if load_type is not None:
            self._credit_drying(session, resolved_id, dt_util.utcnow())
            correct_load_type(session, load_type)
        if label is not None:
            session.label = label.strip() or None
        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()
        sess_rt = next(
            s for s in self.data.zones[resolved_id].sessions if s.session_id == session.session_id
        )
        return {**self.build_evaluation_payload(resolved_id), "session": sess_rt.as_dict()}

    async def async_finish_drying(
        self,
        zone_id: str | None = None,
        session_id: str | None = None,
        feedback: str = FEEDBACK_NONE,
    ) -> dict[str, Any]:
        """Finish an active drying load and optionally apply censoring-safe calibration."""
        if session_id:
            resolved_id, session = self.find_session(session_id)
            if zone_id is not None and self.resolve_zone_id(zone_id) != resolved_id:
                raise ServiceValidationError(
                    f"Session {session_id} is not in zone {zone_id}"
                )
        elif zone_id:
            resolved_id = self.resolve_zone_id(zone_id)
            zone_list = self.store.sessions.get(resolved_id, [])
            if not zone_list:
                raise ServiceValidationError(f"No active drying session in zone: {zone_id}")
            # Pick the load with highest progress (tie-break oldest started_at)
            session = max(
                zone_list,
                key=lambda s: (s.progress_pct, -s.started_at.timestamp()),
            )
        else:
            raise ServiceValidationError("Either zone or session_id is required")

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
        duration_hours = _elapsed_hours(session, now)

        calibration_summary: dict[str, Any] = {
            "applied": False,
            "reason": "disabled" if not bool(self._option(CONF_AUTO_CALIBRATION, DEFAULT_AUTO_CALIBRATION)) else "no_feedback",
        }
        if bool(self._option(CONF_AUTO_CALIBRATION, DEFAULT_AUTO_CALIBRATION)):
            cur_factor, cur_samples = self._auto_calibration_info(resolved_id)
            cal_res = compute_calibration_update(
                current_factor=cur_factor,
                delivered_units=session.delivered_units,
                feedback=feedback,
                elapsed_hours=duration_hours,
                units_elsewhere=session.units_before_move,
            )
            calibration_summary = {
                "applied": cal_res.applied,
                "reason": cal_res.reason,
                "old_factor": cal_res.old_factor,
                "new_factor": cal_res.new_factor,
                "samples": cur_samples + (1 if cal_res.applied else 0),
            }
            if cal_res.applied:
                self.store.auto_calibration[resolved_id] = {
                    "factor": cal_res.new_factor,
                    "samples": cur_samples + 1,
                    "last_updated": now.isoformat(),
                }

        await self.store.async_save()
        self._save_now_marker()
        await self.async_refresh()

        return self._announce_finished(
            session, resolved_id, now, feedback, calibration_summary, len(remaining)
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
            raise ServiceValidationError(f"Invalid load_type: {load_type}")
        resolved_id = self.resolve_zone_id(zone_id)
        self.store.load_types[resolved_id] = load_type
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
            raise HomeAssistantError(f"No matching recommended action for zone {zone.spec.name}")

        if chosen.action_type == ACTION_MANUAL_BOOST_ON:
            await self.async_set_manual_boost(resolved_id, True)
        elif chosen.action_type == ACTION_AC_DRY and chosen.entity_id:
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": chosen.entity_id, "hvac_mode": "dry"},
                blocking=True,
            )
        elif chosen.action_type == ACTION_AC_HEAT and chosen.entity_id:
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": chosen.entity_id, "hvac_mode": "heat"},
                blocking=True,
            )
            if chosen.target_temp is not None:
                await self.hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {
                        "entity_id": chosen.entity_id,
                        "temperature": celsius_to_climate(self.hass, chosen.target_temp),
                    },
                    blocking=True,
                )
        elif chosen.action_type == ACTION_HEATING_UP and chosen.entity_id:
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": chosen.entity_id, "hvac_mode": "heat"},
                blocking=True,
            )
            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                {
                    "entity_id": chosen.entity_id,
                    "temperature": celsius_to_climate(
                        self.hass, chosen.target_temp or DEFAULT_TARGET_HEATING_TEMP
                    ),
                },
                blocking=True,
            )
        elif chosen.action_type == ACTION_HEATING_OFF and chosen.entity_id:
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": chosen.entity_id, "hvac_mode": "off"},
                blocking=True,
            )
        elif chosen.action_type == ACTION_FAN_ON and chosen.entity_id:
            await self.hass.services.async_call(
                "fan",
                "turn_on",
                {"entity_id": chosen.entity_id},
                blocking=True,
            )
        elif chosen.action_type == ACTION_DEHUMIDIFIER_ON and chosen.entity_id:
            await self.hass.services.async_call(
                "humidifier",
                "turn_on",
                {"entity_id": chosen.entity_id},
                blocking=True,
            )
        else:
            raise HomeAssistantError(f"Unsupported recommended action: {chosen.action_type}")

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
            "manual_calibration_factor": zone.manual_calibration_factor,
            "auto_calibration_factor": zone.auto_calibration_factor,
            "auto_calibration_samples": zone.auto_calibration_samples,
            "effective_calibration_factor": zone.effective_calibration_factor,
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
            "active_sessions_count": self.data.active_sessions_count,
            "sessions": [
                {"entry_id": self.entry.entry_id, **s.as_dict()} for s in self.data.sessions
            ],
            "zones": [self._serialize_zone(z) for z in self.data.zones.values()],
        }
