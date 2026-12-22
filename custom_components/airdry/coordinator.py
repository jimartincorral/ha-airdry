"""DataUpdateCoordinator and runtime orchestration for AirDry."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .advisor import AdviceResult, RecommendedAction, evaluate_indoor_advice, evaluate_outdoor_advice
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
    DEBOUNCE_SECONDS,
    DEFAULT_CALIBRATION_FACTOR,
    DEFAULT_MOLD_RH_THRESHOLD,
    DEFAULT_RAIN_PROB_THRESHOLD,
    DEFAULT_TARGET_AC_HEAT_TEMP,
    DEFAULT_TARGET_HEATING_TEMP,
    DEFAULT_UPDATE_INTERVAL,
    DEFAULT_WIND_GUST_THRESHOLD,
    DOMAIN,
    EVENT_ADVICE_CHANGED,
    EVENT_ESTIMATED_DRY,
    EVENT_RAIN_ALERT,
    EVENT_SESSION_FINISHED,
    EVENT_SESSION_STARTED,
    LOAD_NORMAL,
    LOAD_TYPES,
    MAX_DELTA_MINUTES,
    OUTDOOR_ZONE_TYPES,
    RAIN_CONDITIONS,
    STATUS_DRY,
    STATUS_DRYING,
    STATUS_IDLE,
    STATUS_RAIN_ALERT,
    SUBENTRY_TYPE_ZONE,
    SUN_FULL,
    WIND_EXPOSED,
    ZONE_TYPE_INDOOR,
    ZONE_TYPE_OUTDOOR,
    ZONE_TYPE_OUTDOOR_COVERED,
)
from .physics import (
    TOTAL_EFFECTIVE_UNITS,
    HourlyForecastPoint,
    IndoorConditions,
    OutdoorConditions,
    Psychrometrics,
    SessionState,
    ZoneSpec,
    advance_progress,
    clamp,
    compute_indoor_rate,
    compute_psychrometrics,
    estimate_indoor_hours,
    load_factor_for,
    remaining_effective_units,
    simulate_outdoor_drying,
)
from .storage import AirDryStore

_LOGGER = logging.getLogger(__name__)


def _first_not_none(*values: float | None) -> float | None:
    """Return the first value that is not None (preserving 0.0)."""
    for value in values:
        if value is not None:
            return value
    return None


@dataclass(slots=True)
class ZoneRuntimeData:
    """Computed live snapshot for a single drying zone."""

    spec: ZoneSpec
    subentry: ConfigSubentry
    suggested_area: str | None
    status: str
    load_type: str
    session_active: bool
    started_at: datetime | None
    progress_pct: float
    estimate_normal_hours: float
    time_remaining_hours: float | None
    estimated_ready: datetime | None
    psychrometrics: Psychrometrics
    outdoor_ah_gm3: float
    delta_ah_gm3: float
    advice: AdviceResult
    rain_expected_at: datetime | None
    rain_probability: int
    max_wind_gust_kmh: float | None
    exceeds_48h: bool
    rate_pct_h: float
    manual_boost: bool
    has_manual_boost: bool
    available: bool


@dataclass(slots=True)
class AirDryData:
    """Coordinator snapshot for the entire AirDry hub."""

    zones: dict[str, ZoneRuntimeData]
    best_zone_id: str | None
    best_zone_name: str | None
    active_sessions_count: int
    outdoor_conditions: OutdoorConditions


class AirDryCoordinator(DataUpdateCoordinator[AirDryData]):
    """Coordinate sensor reads, weather forecasts, drying sessions, and advice."""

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
        valid_ids = {sub.subentry_id for sub in self._zone_subentries()}
        if self.store.prune_unknown_zones(valid_ids):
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
        if self._unsub_debounce is not None:
            self._unsub_debounce()
        self._unsub_debounce = async_call_later(
            self.hass,
            DEBOUNCE_SECONDS,
            self._async_debounced_refresh,
        )

    @callback
    def _async_debounced_refresh(self, _now: datetime) -> None:
        self._unsub_debounce = None
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def async_shutdown_listeners(self) -> None:
        """Unsubscribe all state-change and debounce listeners."""
        if self._unsub_debounce is not None:
            self._unsub_debounce()
            self._unsub_debounce = None
        while self._unsub_listeners:
            unsub = self._unsub_listeners.pop()
            unsub()

    def _read_float(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            return None
        try:
            return float(state.state)
        except (TypeError, ValueError):
            return None

    def _read_attr_float(self, entity_id: str | None, attr: str) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        val = state.attributes.get(attr)
        if val is None:
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    async def _async_fetch_hourly_forecast(
        self, weather_entity: str | None
    ) -> list[HourlyForecastPoint]:
        if not weather_entity:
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
        for row in raw_list[:48]:
            if not isinstance(row, dict):
                continue
            dt_raw = row.get("datetime")
            dt_obj = dt_util.parse_datetime(str(dt_raw)) if dt_raw else None
            if dt_obj is None:
                continue
            temp = row.get("temperature")
            if temp is None:
                continue
            try:
                temp_f = float(temp)
            except (TypeError, ValueError):
                continue
            rh_raw = row.get("humidity")
            gust_raw = row.get("wind_gust_speed")
            uv_raw = row.get("uv_index")
            points.append(
                HourlyForecastPoint(
                    dt=dt_util.as_utc(dt_obj),
                    temp_c=temp_f,
                    rh_pct=float(rh_raw) if rh_raw is not None else None,
                    wind_kmh=float(row.get("wind_speed") or 0.0),
                    wind_gust_kmh=float(gust_raw) if gust_raw is not None else None,
                    uv_index=float(uv_raw) if uv_raw is not None else None,
                    condition=str(row.get("condition") or ""),
                    precipitation_mm=float(row.get("precipitation") or 0.0),
                    precipitation_probability=float(row.get("precipitation_probability") or 0.0),
                )
            )
        return points

    def _build_outdoor_conditions(
        self,
        forecast: list[HourlyForecastPoint],
        temp_override: str | None = None,
        hum_override: str | None = None,
    ) -> OutdoorConditions:
        weather_id = self.entry.data.get(CONF_WEATHER_ENTITY)
        fallback_id = self.entry.data.get(CONF_FALLBACK_WEATHER_ENTITY)

        temp_c = _first_not_none(
            self._read_float(temp_override),
            self._read_float(self.entry.data.get(CONF_OUTDOOR_TEMP_SENSOR)),
            self._read_attr_float(weather_id, "temperature"),
            self._read_attr_float(fallback_id, "temperature"),
        )
        if temp_c is None:
            temp_c = forecast[0].temp_c if forecast else 15.0

        rh_pct = _first_not_none(
            self._read_float(hum_override),
            self._read_float(self.entry.data.get(CONF_OUTDOOR_HUMIDITY_SENSOR)),
            self._read_attr_float(weather_id, "humidity"),
            self._read_attr_float(fallback_id, "humidity"),
        )
        if rh_pct is None:
            rh_pct = (
                forecast[0].rh_pct
                if (forecast and forecast[0].rh_pct is not None)
                else 60.0
            )

        wind_kmh = _first_not_none(
            self._read_attr_float(weather_id, "wind_speed"),
            self._read_attr_float(fallback_id, "wind_speed"),
            forecast[0].wind_kmh if forecast else 5.0,
        )
        if wind_kmh is None:
            wind_kmh = 5.0

        wind_gust_kmh = _first_not_none(
            self._read_attr_float(weather_id, "wind_gust_speed"),
            self._read_attr_float(fallback_id, "wind_gust_speed"),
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
        is_raining = cond_primary in RAIN_CONDITIONS or cond_fallback in RAIN_CONDITIONS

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

        return OutdoorConditions(
            temp_c=temp_c,
            rh_pct=clamp(rh_pct, 1.0, 100.0),
            wind_kmh=max(0.0, wind_kmh),
            wind_gust_kmh=max(0.0, wind_gust_kmh),
            uv_index=uv_index,
            condition=condition,
            is_raining=is_raining,
        )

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
        now = dt_util.utcnow()
        weather_id = self.entry.data.get(CONF_WEATHER_ENTITY)
        fallback_id = self.entry.data.get(CONF_FALLBACK_WEATHER_ENTITY)

        forecast = await self._async_fetch_hourly_forecast(weather_id)
        if not forecast and fallback_id:
            forecast = await self._async_fetch_hourly_forecast(fallback_id)

        rain_threshold = int(self._option(CONF_RAIN_PROB_THRESHOLD, DEFAULT_RAIN_PROB_THRESHOLD))
        gust_threshold = float(self._option(CONF_WIND_GUST_THRESHOLD, DEFAULT_WIND_GUST_THRESHOLD))
        mold_threshold = float(self._option(CONF_MOLD_RH_THRESHOLD, DEFAULT_MOLD_RH_THRESHOLD))
        default_load = str(self._option(CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL))

        base_outdoor = self._build_outdoor_conditions(forecast)
        base_outdoor_psy = compute_psychrometrics(base_outdoor.temp_c, base_outdoor.rh_pct)
        next_sunset = self._next_sunset()

        schedule_entity = self.entry.data.get(CONF_HEATING_SCHEDULE_ENTITY)
        heating_schedule_on = True
        if schedule_entity:
            sched_state = self.hass.states.get(schedule_entity)
            heating_schedule_on = sched_state is not None and sched_state.state == STATE_ON

        subentries = self._zone_subentries()
        store_dirty = False
        events_to_fire: list[tuple[str, dict[str, Any]]] = []

        # First pass: evaluate all outdoor zones so indoor advice can compare against them
        outdoor_normal_hours: dict[str, tuple[str, float, bool]] = {}
        outdoor_results: dict[str, ZoneRuntimeData] = {}

        for sub in subentries:
            zone_type = str(sub.data.get(CONF_ZONE_TYPE, ZONE_TYPE_INDOOR))
            if zone_type not in OUTDOOR_ZONE_TYPES:
                continue

            spec = ZoneSpec(
                zone_id=sub.subentry_id,
                name=sub.title,
                zone_type=zone_type,
                wind_exposure=str(sub.data.get(CONF_WIND_EXPOSURE, WIND_EXPOSED)),
                sun_exposure=str(sub.data.get(CONF_SUN_EXPOSURE, SUN_FULL)),
                calibration_factor=float(
                    sub.data.get(CONF_CALIBRATION_FACTOR, DEFAULT_CALIBRATION_FACTOR)
                ),
            )
            zone_out = self._build_outdoor_conditions(
                forecast,
                temp_override=sub.data.get(CONF_TEMP_SENSOR),
                hum_override=sub.data.get(CONF_HUMIDITY_SENSOR),
            )
            psy = compute_psychrometrics(zone_out.temp_c, zone_out.rh_pct)

            load_type = self.store.load_types.get(spec.zone_id, default_load)
            if load_type not in LOAD_TYPES:
                load_type = LOAD_NORMAL

            session = self.store.sessions.get(spec.zone_id)
            sim_normal = simulate_outdoor_drying(
                remaining_units_normal=TOTAL_EFFECTIVE_UNITS,
                current=zone_out,
                forecast=forecast,
                zone=spec,
                rain_prob_threshold=rain_threshold,
                now_dt=now,
            )

            if session is not None:
                load_type = session.load_type
                if session.last_tick_at is not None:
                    delta_min = clamp(
                        (now - session.last_tick_at).total_seconds() / 60.0,
                        0.0,
                        MAX_DELTA_MINUTES,
                    )
                    if delta_min > 0:
                        getting_wet = zone_out.is_raining and zone_type == ZONE_TYPE_OUTDOOR
                        session.progress_pct = advance_progress(
                            session.progress_pct,
                            sim_normal.current_rate_pct_h,
                            session.load_type,
                            delta_min,
                            is_getting_wet=getting_wet,
                        )
                        store_dirty = True
                session.last_tick_at = now
                rem_units = remaining_effective_units(session.progress_pct) * load_factor_for(
                    session.load_type
                )
                sim_active = simulate_outdoor_drying(
                    remaining_units_normal=rem_units,
                    current=zone_out,
                    forecast=forecast,
                    zone=spec,
                    rain_prob_threshold=rain_threshold,
                    now_dt=now,
                )
                progress_pct = session.progress_pct
                time_remaining = sim_active.hours
                estimated_ready = (
                    now + timedelta(hours=sim_active.hours) if progress_pct < 100.0 else now
                )
                finishes_after_sunset = (
                    next_sunset is not None and estimated_ready > next_sunset
                )
                advice = evaluate_outdoor_advice(
                    zone_out,
                    psy,
                    sim_active,
                    zone_type=zone_type,
                    wind_gust_threshold_kmh=gust_threshold,
                    finishes_after_sunset=finishes_after_sunset,
                )
                if advice.rain_risk and zone_type == ZONE_TYPE_OUTDOOR:
                    status = STATUS_RAIN_ALERT
                elif progress_pct >= 100.0:
                    status = STATUS_DRY
                else:
                    status = STATUS_DRYING

                if progress_pct >= 100.0 and not session.dry_event_sent:
                    session.dry_event_sent = True
                    store_dirty = True
                    events_to_fire.append(
                        (
                            EVENT_ESTIMATED_DRY,
                            {
                                "entry_id": self.entry.entry_id,
                                "zone_id": spec.zone_id,
                                "zone_name": spec.name,
                                "load_type": session.load_type,
                            },
                        )
                    )

                rain_imminent = zone_out.is_raining or (
                    sim_active.first_rain_in_hours is not None
                    and sim_active.first_rain_in_hours <= 2
                )
                if advice.rain_risk and rain_imminent and not session.rain_alert_sent:
                    session.rain_alert_sent = True
                    store_dirty = True
                    events_to_fire.append(
                        (
                            EVENT_RAIN_ALERT,
                            {
                                "entry_id": self.entry.entry_id,
                                "zone_id": spec.zone_id,
                                "zone_name": spec.name,
                                "raining_now": zone_out.is_raining,
                                "rain_expected_at": (
                                    sim_active.first_rain_at.isoformat()
                                    if sim_active.first_rain_at
                                    else None
                                ),
                                "rain_probability": sim_active.first_rain_prob,
                            },
                        )
                    )

                if session.last_primary_advice != advice.primary_code:
                    prev = session.last_primary_advice
                    session.last_primary_advice = advice.primary_code
                    store_dirty = True
                    if prev is not None:
                        events_to_fire.append(
                            (
                                EVENT_ADVICE_CHANGED,
                                {
                                    "entry_id": self.entry.entry_id,
                                    "zone_id": spec.zone_id,
                                    "zone_name": spec.name,
                                    "previous_advice": prev,
                                    "primary_advice": advice.primary_code,
                                },
                            )
                        )
                sim_for_attrs = sim_active
            else:
                progress_pct = 0.0
                time_remaining = None
                estimated_ready = None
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
                sim_for_attrs = sim_normal

            rain_soon_flag = (
                not zone_out.is_raining
                and sim_for_attrs.first_rain_in_hours is not None
                and (
                    not sim_for_attrs.completed
                    or sim_for_attrs.first_rain_in_hours < sim_for_attrs.hours
                )
            )
            outdoor_normal_hours[spec.zone_id] = (
                spec.name,
                sim_normal.hours,
                zone_out.is_raining or (rain_soon_flag and zone_type == ZONE_TYPE_OUTDOOR),
            )
            outdoor_results[spec.zone_id] = ZoneRuntimeData(
                spec=spec,
                subentry=sub,
                suggested_area=self._area_name_for(sub.data.get(CONF_AREA_ID)),
                status=status,
                load_type=load_type,
                session_active=session is not None,
                started_at=session.started_at if session else None,
                progress_pct=round(progress_pct, 1),
                estimate_normal_hours=round(sim_normal.hours, 1),
                time_remaining_hours=(
                    round(time_remaining, 1) if time_remaining is not None else None
                ),
                estimated_ready=estimated_ready,
                psychrometrics=psy,
                outdoor_ah_gm3=psy.absolute_humidity_gm3,
                delta_ah_gm3=0.0,
                advice=advice,
                rain_expected_at=sim_for_attrs.first_rain_at if rain_soon_flag else None,
                rain_probability=sim_for_attrs.first_rain_prob if rain_soon_flag else 0,
                max_wind_gust_kmh=round(sim_for_attrs.max_wind_gust_kmh, 1),
                exceeds_48h=sim_for_attrs.exceeds_48h,
                rate_pct_h=round(sim_normal.current_rate_pct_h, 2),
                manual_boost=False,
                has_manual_boost=False,
                available=True,
            )

        best_safe_outdoor: tuple[str, float] | None = None
        for name, hrs, has_rain in outdoor_normal_hours.values():
            if has_rain:
                continue
            if best_safe_outdoor is None or hrs < best_safe_outdoor[1]:
                best_safe_outdoor = (name, hrs)

        # Second pass: evaluate indoor zones
        all_zones: dict[str, ZoneRuntimeData] = dict(outdoor_results)

        for sub in subentries:
            zone_type = str(sub.data.get(CONF_ZONE_TYPE, ZONE_TYPE_INDOOR))
            if zone_type != ZONE_TYPE_INDOOR:
                continue

            spec = ZoneSpec(
                zone_id=sub.subentry_id,
                name=sub.title,
                zone_type=zone_type,
                calibration_factor=float(
                    sub.data.get(CONF_CALIBRATION_FACTOR, DEFAULT_CALIBRATION_FACTOR)
                ),
            )
            temp_c = self._read_float(sub.data.get(CONF_TEMP_SENSOR))
            rh_pct = self._read_float(sub.data.get(CONF_HUMIDITY_SENSOR))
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
                target = hst.attributes.get("temperature")
                target_f = float(target) if target is not None else None
                if heater_target_temp is None and target_f is not None:
                    heater_target_temp = target_f
                if hst.state in ("heat", "auto") and (
                    target_f is None or target_f >= temp_val + 0.5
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

            indoor_cond = IndoorConditions(
                temp_c=temp_val,
                rh_pct=rh_val,
                outdoor_ah_gm3=base_outdoor_psy.absolute_humidity_gm3,
                window_open=window_open,
                heater_active=heater_active,
                heating_schedule_on=heating_schedule_on,
                dehumidifier_active=dehum_active,
                ac_mode=ac_mode,
                fan_active=fan_active,
                manual_boost_active=manual_boost,
            )
            room_psy = compute_psychrometrics(temp_val, rh_val)
            rate = compute_indoor_rate(indoor_cond, spec.calibration_factor)
            est_normal = estimate_indoor_hours(TOTAL_EFFECTIVE_UNITS, rate)

            load_type = self.store.load_types.get(spec.zone_id, default_load)
            if load_type not in LOAD_TYPES:
                load_type = LOAD_NORMAL

            session = self.store.sessions.get(spec.zone_id)
            if session is not None:
                load_type = session.load_type
                if session.last_tick_at is not None and available:
                    delta_min = clamp(
                        (now - session.last_tick_at).total_seconds() / 60.0,
                        0.0,
                        MAX_DELTA_MINUTES,
                    )
                    if delta_min > 0:
                        session.progress_pct = advance_progress(
                            session.progress_pct,
                            rate,
                            session.load_type,
                            delta_min,
                        )
                        store_dirty = True
                session.last_tick_at = now
                progress_pct = session.progress_pct
                rem_units = remaining_effective_units(progress_pct) * load_factor_for(
                    session.load_type
                )
                time_remaining = estimate_indoor_hours(rem_units, rate)
                estimated_ready = (
                    now + timedelta(hours=time_remaining) if progress_pct < 100.0 else now
                )
                status = STATUS_DRY if progress_pct >= 100.0 else STATUS_DRYING
                eval_hours = time_remaining
            else:
                progress_pct = 0.0
                time_remaining = None
                estimated_ready = None
                status = STATUS_IDLE
                eval_hours = est_normal

            advice = evaluate_indoor_advice(
                indoor_cond,
                room_psy,
                outdoor_temp_c=base_outdoor.temp_c,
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

            if session is not None:
                if progress_pct >= 100.0 and not session.dry_event_sent:
                    session.dry_event_sent = True
                    store_dirty = True
                    events_to_fire.append(
                        (
                            EVENT_ESTIMATED_DRY,
                            {
                                "entry_id": self.entry.entry_id,
                                "zone_id": spec.zone_id,
                                "zone_name": spec.name,
                                "load_type": session.load_type,
                            },
                        )
                    )
                if session.last_primary_advice != advice.primary_code:
                    prev = session.last_primary_advice
                    session.last_primary_advice = advice.primary_code
                    store_dirty = True
                    if prev is not None:
                        events_to_fire.append(
                            (
                                EVENT_ADVICE_CHANGED,
                                {
                                    "entry_id": self.entry.entry_id,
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
                session_active=session is not None,
                started_at=session.started_at if session else None,
                progress_pct=round(progress_pct, 1),
                estimate_normal_hours=round(est_normal, 1),
                time_remaining_hours=(
                    round(time_remaining, 1) if time_remaining is not None else None
                ),
                estimated_ready=estimated_ready,
                psychrometrics=room_psy,
                outdoor_ah_gm3=round(base_outdoor_psy.absolute_humidity_gm3, 1),
                delta_ah_gm3=round(
                    room_psy.absolute_humidity_gm3 - base_outdoor_psy.absolute_humidity_gm3,
                    1,
                ),
                advice=advice,
                rain_expected_at=None,
                rain_probability=0,
                max_wind_gust_kmh=None,
                exceeds_48h=False,
                rate_pct_h=round(rate, 2),
                manual_boost=manual_boost,
                has_manual_boost=has_manual_boost,
                available=available,
            )

        if store_dirty:
            await self.store.async_save()

        for event_name, payload in events_to_fire:
            self.hass.bus.async_fire(event_name, payload)

        best_zone = self._select_best_zone(all_zones)
        active_count = sum(1 for z in all_zones.values() if z.session_active)
        return AirDryData(
            zones=all_zones,
            best_zone_id=best_zone.spec.zone_id if best_zone else None,
            best_zone_name=best_zone.spec.name if best_zone else None,
            active_sessions_count=active_count,
            outdoor_conditions=base_outdoor,
        )

    def _select_best_zone(self, zones: dict[str, ZoneRuntimeData]) -> ZoneRuntimeData | None:
        candidates = [z for z in zones.values() if z.available]
        if not candidates:
            return None
        safe_candidates = [z for z in candidates if not z.advice.rain_risk]
        pool = safe_candidates if safe_candidates else candidates
        return min(pool, key=lambda z: z.estimate_normal_hours)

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

    async def async_start_drying(
        self,
        zone_id: str,
        load_type: str | None = None,
        initial_progress: float = 0.0,
    ) -> dict[str, Any]:
        """Start (or restart) a drying session in a zone."""
        resolved_id = self.resolve_zone_id(zone_id)
        default_load = str(self._option(CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL))
        chosen_load = load_type or self.store.load_types.get(resolved_id, default_load)
        if chosen_load not in LOAD_TYPES:
            raise ServiceValidationError(f"Invalid load_type: {chosen_load}")

        now = dt_util.utcnow()
        self.store.load_types[resolved_id] = chosen_load
        self.store.sessions[resolved_id] = SessionState(
            started_at=now,
            load_type=chosen_load,
            progress_pct=clamp(float(initial_progress), 0.0, 100.0),
            last_tick_at=now,
        )
        await self.store.async_save()
        await self.async_refresh()

        zone = self.data.zones[resolved_id]
        self.hass.bus.async_fire(
            EVENT_SESSION_STARTED,
            {
                "entry_id": self.entry.entry_id,
                "zone_id": zone.spec.zone_id,
                "zone_name": zone.spec.name,
                "load_type": zone.load_type,
                "estimated_hours": zone.time_remaining_hours,
                "primary_advice": zone.advice.primary_code,
            },
        )
        return self.build_evaluation_payload(resolved_id)

    async def async_move_drying(self, from_zone: str, to_zone: str) -> dict[str, Any]:
        """Move an active drying session while preserving progress and start time."""
        src_id = self.resolve_zone_id(from_zone)
        dst_id = self.resolve_zone_id(to_zone)
        if src_id == dst_id:
            return self.build_evaluation_payload(dst_id)
        session = self.store.sessions.pop(src_id, None)
        if session is None:
            raise ServiceValidationError(f"No active drying session in zone: {from_zone}")

        session.rain_alert_sent = False
        session.last_tick_at = dt_util.utcnow()
        self.store.sessions[dst_id] = session
        self.store.load_types[dst_id] = session.load_type
        self.store.manual_boosts.pop(src_id, None)
        await self.store.async_save()
        await self.async_refresh()
        return self.build_evaluation_payload(dst_id)

    async def async_finish_drying(self, zone_id: str) -> dict[str, Any]:
        """Finish an active drying session and return its summary."""
        resolved_id = self.resolve_zone_id(zone_id)
        session = self.store.sessions.pop(resolved_id, None)
        if session is None:
            raise ServiceValidationError(f"No active drying session in zone: {zone_id}")

        self.store.manual_boosts.pop(resolved_id, None)
        duration_hours = round(
            max(0.0, (dt_util.utcnow() - session.started_at).total_seconds() / 3600.0),
            2,
        )
        sub = self.entry.subentries.get(resolved_id)
        zone_name = sub.title if sub else resolved_id
        await self.store.async_save()
        await self.async_refresh()

        summary = {
            "entry_id": self.entry.entry_id,
            "zone_id": resolved_id,
            "zone_name": zone_name,
            "load_type": session.load_type,
            "elapsed_hours": duration_hours,
            "final_progress_pct": round(session.progress_pct, 1),
        }
        self.hass.bus.async_fire(EVENT_SESSION_FINISHED, summary)
        return summary

    async def async_set_load_type(self, zone_id: str, load_type: str) -> None:
        """Update selected load type for a zone (and its active session if any)."""
        if load_type not in LOAD_TYPES:
            raise ServiceValidationError(f"Invalid load_type: {load_type}")
        resolved_id = self.resolve_zone_id(zone_id)
        self.store.load_types[resolved_id] = load_type
        if resolved_id in self.store.sessions:
            self.store.sessions[resolved_id].load_type = load_type
        await self.store.async_save()
        await self.async_refresh()

    async def async_set_manual_boost(self, zone_id: str, enabled: bool) -> None:
        """Toggle the manual AC/fan boost flag for an indoor zone."""
        resolved_id = self.resolve_zone_id(zone_id)
        self.store.manual_boosts[resolved_id] = enabled
        await self.store.async_save()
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
                    {"entity_id": chosen.entity_id, "temperature": chosen.target_temp},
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
                    "temperature": chosen.target_temp or DEFAULT_TARGET_HEATING_TEMP,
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
        return {
            "zone_id": zone.spec.zone_id,
            "name": zone.spec.name,
            "zone_type": zone.spec.zone_type,
            "area": zone.suggested_area,
            "status": zone.status,
            "load_type": zone.load_type,
            "session_active": zone.session_active,
            "started_at": zone.started_at.isoformat() if zone.started_at else None,
            "progress_pct": zone.progress_pct,
            "estimate_normal_hours": zone.estimate_normal_hours,
            "time_remaining_hours": zone.time_remaining_hours,
            "estimated_ready": zone.estimated_ready.isoformat() if zone.estimated_ready else None,
            "temperature_c": round(zone.psychrometrics.temp_c, 1),
            "humidity_pct": round(zone.psychrometrics.rh_pct, 1),
            "vpd_kpa": round(zone.psychrometrics.vpd_kpa, 2),
            "wet_bulb_c": round(zone.psychrometrics.wet_bulb_c, 1),
            "wet_bulb_depression_c": round(zone.psychrometrics.wet_bulb_depression_c, 1),
            "absolute_humidity_gm3": round(zone.psychrometrics.absolute_humidity_gm3, 1),
            "outdoor_ah_gm3": round(zone.outdoor_ah_gm3, 1),
            "delta_ah_gm3": round(zone.delta_ah_gm3, 1),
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
        }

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
            "zones": [self._serialize_zone(z) for z in self.data.zones.values()],
        }
