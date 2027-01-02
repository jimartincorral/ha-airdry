"""Pure-Python psychrometric and laundry drying physics model for AirDry."""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
from typing import Any, NamedTuple

from .const import (
    CONDITION_SUN_FACTORS,
    DEFAULT_CALIBRATION_FACTOR,
    DEFAULT_RAIN_PROB_THRESHOLD,
    DEFAULT_ROOM_SIZE_M2,
    DEFAULT_SPIN_SPEED,
    DEFAULT_SUN_FACTOR,
    DRY_LOAD_RAIN_LOOKAHEAD_HOURS,
    FEEDBACK_ALREADY_DRY,
    FEEDBACK_JUST_RIGHT,
    FEEDBACK_NONE,
    FEEDBACK_OPTIONS,
    FEEDBACK_STILL_DAMP,
    FORECAST_MAX_AGE_HOURS,
    HANG_FROM_HOUR,
    HANG_UNTIL_HOUR,
    LOAD_FACTORS,
    LOAD_NORMAL,
    LOAD_SIZE_FACTORS,
    LOAD_SIZE_MEDIUM,
    MAX_AUTO_CALIBRATION_FACTOR,
    MAX_CALIBRATION_FACTOR,
    MAX_CALIBRATION_SHARE_ELSEWHERE,
    MAX_ESTIMATE_HOURS,
    MAX_INDOOR_HOURS,
    MAX_SIMULATION_HOURS,
    MIN_AUTO_CALIBRATION_FACTOR,
    MIN_EFFECTIVE_CALIBRATION_FACTOR,
    MIN_FEEDBACK_HOURS,
    MIN_WAIT_GAIN_HOURS,
    RAIN_CONDITIONS,
    STILL_DAMP_NEED,
    SUN_EXPOSURE_FACTORS,
    SUN_FULL,
    WAIT_COST,
    WATER_AFTER_SPIN_PCT,
    WIND_EXPOSED,
    WIND_EXPOSURE_FACTORS,
    ZONE_TYPE_OUTDOOR,
    ZONE_TYPE_OUTDOOR_COVERED,
)

# Magnus-Tetens saturation vapor pressure constants (kPa, °C)
_MAGNUS_A = 0.61078
_MAGNUS_B = 17.27
_MAGNUS_C = 237.3

# Two-phase drying curve: constant-rate (0-70%) then falling-rate (70-100%)
_FALLING_START_PCT = 70.0
_FALLING_SPAN = 30.0
_FALLING_MIN_FACTOR = 0.35
_FALLING_SLOPE = 1.0 - _FALLING_MIN_FACTOR
_FALLING_TOTAL_UNITS = (_FALLING_SPAN / _FALLING_SLOPE) * math.log(1.0 / _FALLING_MIN_FACTOR)
TOTAL_EFFECTIVE_UNITS = _FALLING_START_PCT + _FALLING_TOTAL_UNITS

# Empirical drying model base rates (effective units of a normal load per hour per °C WBD)
_INDOOR_BASE_COEFF = 2.05
_OUTDOOR_BASE_COEFF = 1.95
_MIN_WBD_INDOOR = 0.4
_MIN_WBD_OUTDOOR = 0.3
_MIN_DRY_RATE = 0.8
_REWET_RATE_PCT_H = 12.0
_SOLAR_COEFF = 14.0  # Effective units per hour in strong summer sun
_STRONG_SUN_WM2 = 900.0

# How a room takes up the water of the laundry
_NORMAL_LOAD_WATER_G = 2000.0
_CEILING_HEIGHT_M = 2.5
_MOISTURE_BUFFER = 5.0  # Walls and furniture take up water too, relative to the air
_AIR_CHANGES_CLOSED = 1.0  # Per hour, with outdoors and the rest of the home
_AIR_CHANGES_WINDOW = 5.0
# m³ of air per hour that a device dries to its lowest humidity
_DRIED_AIR_DEHUMIDIFIER = 70.0  # 250 g/h at 20 °C and 60%
_DRIED_AIR_AC = {"dry": 115.0, "cool": 70.0}
_LOWEST_DRIED_RH_PCT = 40.0

_HOUR = timedelta(hours=1)
# Forecast values that change steadily from one point to the next
_GRADUAL_FORECAST_FIELDS = (
    "temp_c",
    "rh_pct",
    "wind_kmh",
    "wind_gust_kmh",
    "uv_index",
    "cloud_coverage_pct",
)


@dataclass(frozen=True, slots=True)
class Psychrometrics:
    """Thermodynamic moisture metrics for air at a given temperature and RH."""

    temp_c: float
    rh_pct: float
    saturation_vapor_pressure_kpa: float
    actual_vapor_pressure_kpa: float
    vpd_kpa: float
    absolute_humidity_gm3: float
    dew_point_c: float
    wet_bulb_c: float
    wet_bulb_depression_c: float


@dataclass(frozen=True, slots=True)
class HourlyForecastPoint:
    """Normalized hourly weather forecast point."""

    dt: datetime
    temp_c: float
    rh_pct: float | None = None
    wind_kmh: float = 0.0
    wind_gust_kmh: float | None = None
    uv_index: float | None = None
    cloud_coverage_pct: float | None = None
    sun: float = 0.0  # See sun_strength
    condition: str = ""
    precipitation_mm: float = 0.0
    precipitation_probability: float = 0.0


@dataclass(frozen=True, slots=True)
class OutdoorConditions:
    """Current outdoor atmospheric measurements."""

    temp_c: float
    rh_pct: float
    wind_kmh: float = 0.0
    wind_gust_kmh: float = 0.0
    sun: float = 0.0  # See sun_strength
    condition: str = ""
    is_raining: bool = False


@dataclass(frozen=True, slots=True)
class IndoorConditions:
    """Current indoor room measurements and equipment state."""

    temp_c: float
    rh_pct: float
    outdoor_ah_gm3: float
    window_open: bool = False
    heater_active: bool = False
    heating_schedule_on: bool = True
    dehumidifier_active: bool = False
    ac_mode: str = "off"
    fan_active: bool = False
    manual_boost_active: bool = False
    room_size_m2: float = DEFAULT_ROOM_SIZE_M2
    background_ah_gm3: float | None = None  # Without laundry; None if rh_pct is that

    @property
    def water_removed(self) -> bool:
        """Return whether a window or a device may be taking water out of the room."""
        return (
            self.window_open
            or self.dehumidifier_active
            or self.manual_boost_active
            or self.ac_mode not in ("off", "heat", "fan_only")
        )


@dataclass(frozen=True, slots=True)
class ZoneSpec:
    """Static physical configuration of a drying zone."""

    zone_id: str
    name: str
    zone_type: str
    wind_exposure: str = WIND_EXPOSED
    sun_exposure: str = SUN_FULL
    calibration_factor: float = DEFAULT_CALIBRATION_FACTOR


class Load(NamedTuple):
    """What the model needs to know about a load."""

    progress_pct: float = 0.0
    factor: float = 1.0  # See load_factor_for
    size: float = 1.0  # Amount of laundry, relative to a medium load


@dataclass(slots=True)
class SessionState:
    """Mutable state of an active drying session."""

    started_at: datetime
    load_type: str = LOAD_NORMAL
    load_size: str = LOAD_SIZE_MEDIUM
    spin_speed: int = DEFAULT_SPIN_SPEED
    progress_pct: float = 0.0
    last_tick_at: datetime | None = None
    dry_event_sent: bool = False
    rain_alert_sent: bool = False
    last_primary_advice: str | None = None
    session_id: str = ""
    label: str | None = None
    delivered_units: float = 0.0
    initial_units: float = 0.0  # Part of delivered_units it was started with
    units_before_move: float = 0.0  # Part of delivered_units from earlier zones
    uncounted_units: float = 0.0  # Drying it got that didn't get it as far as expected
    damp_units: float = 0.0  # All drying it had got when it was last found damp
    room_ah_gm3: float | None = None  # Absolute humidity of the room without the laundry
    # For the history. The first estimate has the hours from the start and its conditions
    first_estimate: dict[str, float] | None = None
    dry_at: datetime | None = None  # When it should have been dry
    damp_at: datetime | None = None  # When it was last found damp
    seems_dry_at: datetime | None = None  # When the room's humidity first told it's dry
    moved: bool = False
    rain_clear_since: datetime | None = None  # Not stored; a restart restarts the wait

    @property
    def load(self) -> Load:
        """Return what the model needs to know about the load."""
        return Load(
            self.progress_pct,
            load_factor_for(self.load_type, self.spin_speed),
            LOAD_SIZE_FACTORS.get(self.load_size, 1.0),
        )


@dataclass(frozen=True, slots=True)
class CalibrationUpdateResult:
    """Outcome of applying censoring-safe finish feedback to zone calibration."""

    applied: bool
    reason: str
    old_factor: float
    new_factor: float


@dataclass(frozen=True, slots=True)
class OutdoorSimulationResult:
    """Result of the 48-hour outdoor drying simulation."""

    hours: float
    completed: bool
    exceeds_48h: bool
    first_rain_in_hours: int | None
    first_rain_at: datetime | None
    first_rain_prob: int
    max_wind_gust_kmh: float
    current_rate_pct_h: float

    @property
    def rain_expected(self) -> bool:
        """Return whether rain is forecast before the load dries, or soon if it is dry."""
        if self.first_rain_in_hours is None:
            return False
        return not self.completed or self.hours == 0.0 or self.first_rain_in_hours < self.hours


def clamp(value: float, low: float, high: float) -> float:
    """Clamp value into the closed interval [low, high]."""
    return max(low, min(high, value))


def _clamp_calibration(factor: float) -> float:
    return clamp(factor, MIN_EFFECTIVE_CALIBRATION_FACTOR, MAX_CALIBRATION_FACTOR)


def _temp_factor(temp_c: float) -> float:
    """Gentle diffusivity/vapor-mobility adjustment for temperature (°C)."""
    return clamp(0.70 + 0.015 * temp_c, 0.55, 1.30)


def remaining_effective_units(progress_pct: float) -> float:
    """Return remaining drying effort in effective units for a 0-100% progress."""
    p = clamp(progress_pct, 0.0, 100.0)
    if p >= 100.0:
        return 0.0
    if p >= _FALLING_START_PCT:
        g = max(
            _FALLING_MIN_FACTOR,
            1.0 - _FALLING_SLOPE * ((p - _FALLING_START_PCT) / _FALLING_SPAN),
        )
        return (_FALLING_SPAN / _FALLING_SLOPE) * math.log(g / _FALLING_MIN_FACTOR)
    return (_FALLING_START_PCT - p) + _FALLING_TOTAL_UNITS


def _drying_speed(rem_units: float) -> float:
    """Return the progress in percent that a load makes per effective unit."""
    if rem_units <= 0.0:
        return 0.0
    if rem_units >= _FALLING_TOTAL_UNITS:
        return 1.0
    return _FALLING_MIN_FACTOR * math.exp(_FALLING_SLOPE * rem_units / _FALLING_SPAN)


def progress_from_remaining_units(rem_units: float) -> float:
    """Invert remaining_effective_units back to a 0-100% progress percentage."""
    if rem_units <= 0.0:
        return 100.0
    if rem_units >= _FALLING_TOTAL_UNITS:
        return clamp(_FALLING_START_PCT - (rem_units - _FALLING_TOTAL_UNITS), 0.0, _FALLING_START_PCT)
    g = _drying_speed(rem_units)
    return clamp(
        _FALLING_START_PCT + (_FALLING_SPAN / _FALLING_SLOPE) * (1.0 - g),
        _FALLING_START_PCT,
        100.0,
    )


# How far a load can be at most if it is still damp
STILL_DAMP_PROGRESS_PCT = progress_from_remaining_units(
    TOTAL_EFFECTIVE_UNITS * (1.0 - 1.0 / STILL_DAMP_NEED)
)


def _wet_bulb(temp_c: float, rh_pct: float) -> float:
    """Return the wet-bulb temperature in °C, as approximated by Stull (2011)."""
    return (
        temp_c * math.atan(0.151977 * math.sqrt(rh_pct + 8.313659))
        + math.atan(temp_c + rh_pct)
        - math.atan(rh_pct - 1.676331)
        + 0.00391838 * (rh_pct ** 1.5) * math.atan(0.023101 * rh_pct)
        - 4.686035
    )


def compute_psychrometrics(temp_c: float, rh_pct: float) -> Psychrometrics:
    """Compute vapor pressure, VPD, AH, dew point, and Stull wet-bulb metrics."""
    rh = clamp(rh_pct, 1.0, 100.0)
    es = _MAGNUS_A * math.exp((_MAGNUS_B * temp_c) / (temp_c + _MAGNUS_C))
    ea = es * (rh / 100.0)
    vpd = max(0.0, es - ea)
    ah = _absolute_humidity(temp_c, rh)
    gamma = math.log(rh / 100.0) + (_MAGNUS_B * temp_c) / (_MAGNUS_C + temp_c)
    dew_point = (_MAGNUS_C * gamma) / (_MAGNUS_B - gamma)

    wet_bulb = _wet_bulb(temp_c, rh)
    wet_bulb_depression = max(0.0, temp_c - wet_bulb)

    return Psychrometrics(
        temp_c=temp_c,
        rh_pct=rh,
        saturation_vapor_pressure_kpa=es,
        actual_vapor_pressure_kpa=ea,
        vpd_kpa=vpd,
        absolute_humidity_gm3=ah,
        dew_point_c=dew_point,
        wet_bulb_c=wet_bulb,
        wet_bulb_depression_c=wet_bulb_depression,
    )


def compute_indoor_rate(
    cond: IndoorConditions,
    calibration_factor: float = DEFAULT_CALIBRATION_FACTOR,
) -> float:
    """Compute indoor drying rate (effective units of normal load per hour).

    Windows and devices only count for the air they move over the laundry. The water they
    remove shows in the humidity, which is measured, or simulated for later hours.
    """
    return _indoor_rate(cond, cond.rh_pct, calibration_factor)


def _indoor_rate(cond: IndoorConditions, rh_pct: float, calibration_factor: float) -> float:
    """Return compute_indoor_rate at another humidity. Simulations call it very often."""
    rh = clamp(rh_pct, 1.0, 100.0)
    f_air = 1.12 if cond.window_open else 1.00

    f_equip = 1.00
    if cond.dehumidifier_active:
        f_equip *= 1.15
    if cond.ac_mode in {"dry", "heat", "cool", "heat_cool", "fan_only"}:
        f_equip *= 1.45
    if cond.fan_active or cond.manual_boost_active:
        f_equip *= 1.55
    f_equip = min(f_equip, 2.55)

    # A heater only counts as active until the room is warm, so this is for the heat to come
    f_heat = 1.12 if (cond.heater_active and cond.heating_schedule_on) else 1.00

    any_air_assist = (
        cond.window_open
        or cond.fan_active
        or cond.manual_boost_active
        or cond.dehumidifier_active
        or cond.ac_mode != "off"
    )
    f_stagnation = 0.85 if (rh >= 75.0 and not any_air_assist) else 1.00

    rate = (
        _INDOOR_BASE_COEFF
        * max(cond.temp_c - _wet_bulb(cond.temp_c, rh), _MIN_WBD_INDOOR)
        * _temp_factor(cond.temp_c)
        * f_air
        * f_equip
        * f_heat
        * f_stagnation
        * _clamp_calibration(calibration_factor)
    )
    return max(_MIN_DRY_RATE, rate)


def compute_outdoor_rate(
    temp_c: float,
    rh_pct: float,
    wind_kmh: float,
    sun: float,
    is_raining: bool,
    zone_type: str = ZONE_TYPE_OUTDOOR,
    wind_exposure: str = WIND_EXPOSED,
    sun_exposure: str = SUN_FULL,
    calibration_factor: float = DEFAULT_CALIBRATION_FACTOR,
) -> float:
    """Compute outdoor drying rate (effective units of normal load per hour)."""
    cal = _clamp_calibration(calibration_factor)
    rh = clamp(rh_pct, 1.0, 100.0)
    if is_raining and zone_type == ZONE_TYPE_OUTDOOR:
        return 0.0

    psy = compute_psychrometrics(temp_c, rh)
    wind_factor_exp = WIND_EXPOSURE_FACTORS.get(wind_exposure, 1.0)
    sun_factor_exp = SUN_EXPOSURE_FACTORS.get(sun_exposure, 1.0)

    eff_wind = max(0.0, wind_kmh) * wind_factor_exp
    f_wind = 1.0 + 0.14 * (min(eff_wind, 35.0) ** 0.75)
    base = (
        _OUTDOOR_BASE_COEFF
        * max(psy.wet_bulb_depression_c, _MIN_WBD_OUTDOOR)
        * _temp_factor(temp_c)
        * f_wind
    )

    if is_raining and zone_type == ZONE_TYPE_OUTDOOR_COVERED:
        if rh >= 96.0:
            return 0.0
        return max(_MIN_DRY_RATE, 0.65 * base * cal)

    solar = _SOLAR_COEFF * clamp(sun, 0.0, 1.0) * sun_factor_exp
    return max(_MIN_DRY_RATE, (base + solar) * cal)


def sun_strength(
    sun_elevation: float,
    condition: str,
    cloud_coverage_pct: float | None = None,
    reported_uv: float | None = None,
) -> float:
    """Return the heat of the sun that gets through the clouds, 1 being strong summer sun.

    It is worked out from the height of the sun. The UV index is no measure of it, because
    it drops much more than the heat when the sun is low. Some weather providers don't
    report one either, and others, such as Met.no, report that of a clear sky. One that is
    lower than in a clear sky still tells how much the clouds let through.
    """
    if sun_elevation <= 0.0:
        return 0.0
    sin_elevation = math.sin(math.radians(sun_elevation))
    # Clear sky: Haurwitz (1945). Clouds: Kasten and Czeplak (1980).
    clear_sky_wm2 = 1098.0 * sin_elevation * math.exp(-0.057 / sin_elevation)
    if cloud_coverage_pct is not None:
        sun_factor = 1.0 - 0.75 * (clamp(cloud_coverage_pct, 0.0, 100.0) / 100.0) ** 3.4
    else:
        sun_factor = CONDITION_SUN_FACTORS.get(condition, DEFAULT_SUN_FACTOR)
    if reported_uv is not None:
        # Madronich (2007). Reported values can be rounded down by up to 0.5.
        clear_sky_uv = 12.5 * sin_elevation**2.42
        sun_factor = min(sun_factor, (max(0.0, reported_uv) + 0.5) / clear_sky_uv)
    return min(1.0, clear_sky_wm2 / _STRONG_SUN_WM2) * sun_factor


def upcoming_forecast(
    forecast: list[HourlyForecastPoint], now_dt: datetime
) -> list[HourlyForecastPoint]:
    """Drop forecast points before the one that covers now_dt."""
    start = 0
    for i, point in enumerate(forecast):
        if point.dt <= now_dt:
            start = i
    if start == len(forecast) - 1 and forecast[start].dt <= now_dt - timedelta(hours=1):
        return []
    return forecast[start:]


def hourly_forecast(
    points: Iterable[HourlyForecastPoint],
    now_dt: datetime,
    current: HourlyForecastPoint | None = None,
) -> list[HourlyForecastPoint]:
    """Return a forecast point for each hour, from the one that covers now_dt.

    Some weather providers only forecast every few hours. Between two of their points,
    measurements change steadily, and the condition and rain stay those of the first one.
    If the first point is hours away, the current weather covers the time until then, or
    that point without its rain if there are no current readings.
    """
    upcoming = upcoming_forecast(sorted(points, key=lambda point: point.dt), now_dt)
    if not upcoming:
        return []
    first = upcoming[0]
    wait_h = math.ceil((first.dt - now_dt) / _HOUR)
    if wait_h > 1:
        upcoming.insert(0, replace(current or _without_rain(first), dt=first.dt - wait_h * _HOUR))

    hourly: list[HourlyForecastPoint] = []
    for point, following in itertools.pairwise(upcoming):
        gap_h = (following.dt - point.dt) / _HOUR
        hourly.append(point)
        hourly.extend(
            _forecast_between(point, following, hours, gap_h)
            for hours in range(1, math.ceil(gap_h))
        )
    hourly.append(upcoming[-1])
    # A forecast is used for hours after its last update, and still covers the simulation then
    return hourly[: MAX_SIMULATION_HOURS + FORECAST_MAX_AGE_HOURS + 1]


def _without_rain(point: HourlyForecastPoint) -> HourlyForecastPoint:
    return replace(
        point,
        condition="" if point.condition in RAIN_CONDITIONS else point.condition,
        precipitation_mm=0.0,
        precipitation_probability=0.0,
    )


def _forecast_between(
    point: HourlyForecastPoint, following: HourlyForecastPoint, hours: int, gap_h: float
) -> HourlyForecastPoint:
    """Return the forecast some hours after a point."""
    changes = {
        name: start + (end - start) * hours / gap_h
        for name in _GRADUAL_FORECAST_FIELDS
        if (start := getattr(point, name)) is not None
        and (end := getattr(following, name)) is not None
    }
    return replace(point, dt=point.dt + hours * _HOUR, **changes)


def _align_forecast_to_now(
    forecast: list[HourlyForecastPoint],
    ref_now: datetime,
) -> tuple[float | None, float | None, float, HourlyForecastPoint | None, list[HourlyForecastPoint]]:
    """Interpolate forecast to ref_now and return (temp, rh, first_step_hours, current_fp, future_points)."""
    if not forecast:
        return None, None, 1.0, None, []

    base_idx: int | None = None
    for i, point in enumerate(forecast):
        if point.dt <= ref_now:
            base_idx = i
        else:
            break

    if base_idx is not None:
        p0 = forecast[base_idx]
        if base_idx + 1 < len(forecast):
            p1 = forecast[base_idx + 1]
            span_s = (p1.dt - p0.dt).total_seconds()
            if span_s > 0.0:
                frac = clamp((ref_now - p0.dt).total_seconds() / span_s, 0.0, 1.0)
                fc_now_temp = p0.temp_c + frac * (p1.temp_c - p0.temp_c)
                if p0.rh_pct is not None and p1.rh_pct is not None:
                    fc_now_rh: float | None = p0.rh_pct + frac * (p1.rh_pct - p0.rh_pct)
                else:
                    fc_now_rh = p0.rh_pct if p0.rh_pct is not None else p1.rh_pct
                first_step_hours = clamp((p1.dt - ref_now).total_seconds() / 3600.0, 1.0 / 60.0, 1.0)
                return fc_now_temp, fc_now_rh, first_step_hours, p0, forecast[base_idx + 1 :]
            return p0.temp_c, p0.rh_pct, 1.0, p0, forecast[base_idx + 1 :]
        return p0.temp_c, p0.rh_pct, 1.0, p0, []

    p0 = forecast[0]
    gap_h = (p0.dt - ref_now).total_seconds() / 3600.0
    if gap_h <= 1.5:
        return p0.temp_c, p0.rh_pct, clamp(gap_h, 1.0 / 60.0, 1.0), p0, forecast
    return p0.temp_c, p0.rh_pct, 1.0, p0, forecast[1:]


def _is_rain_point(point: HourlyForecastPoint, rain_prob_threshold: float) -> bool:
    return (
        point.condition in RAIN_CONDITIONS
        or point.precipitation_mm > 0.1
        or point.precipitation_probability >= rain_prob_threshold
    )


def _first_rain_within(
    forecast: list[HourlyForecastPoint],
    now_dt: datetime,
    rain_prob_threshold: float,
    max_hours: float,
) -> tuple[int, datetime, int] | None:
    """Return (hours from now, time, probability) of the first forecast rain."""
    for point in upcoming_forecast(forecast, now_dt):
        hours = max(0.0, (point.dt - now_dt).total_seconds() / 3600.0)
        if hours > max_hours:
            return None
        if _is_rain_point(point, rain_prob_threshold):
            return round(hours), point.dt, round(point.precipitation_probability)
    return None


def _outdoor_rate(
    zone: ZoneSpec,
    *,
    temp_c: float,
    rh_pct: float,
    wind_kmh: float,
    sun: float,
    is_raining: bool,
) -> float:
    return compute_outdoor_rate(
        temp_c=temp_c,
        rh_pct=rh_pct,
        wind_kmh=wind_kmh,
        sun=sun,
        is_raining=is_raining,
        zone_type=zone.zone_type,
        wind_exposure=zone.wind_exposure,
        sun_exposure=zone.sun_exposure,
        calibration_factor=zone.calibration_factor,
    )


def _current_outdoor_rate(
    current: OutdoorConditions, zone: ZoneSpec, is_raining: bool | None = None
) -> float:
    return _outdoor_rate(
        zone,
        temp_c=current.temp_c,
        rh_pct=current.rh_pct,
        wind_kmh=current.wind_kmh,
        sun=current.sun,
        is_raining=current.is_raining if is_raining is None else is_raining,
    )


class _OutdoorStep(NamedTuple):
    """One hour, or the rest of the current one, in an outdoor zone."""

    start: datetime
    hours: float
    rate_pct_h: float
    is_rain: bool
    rain_prob: float
    forecast_dt: datetime  # Start of the forecast hour
    gust_kmh: float


def _outdoor_steps(
    current: OutdoorConditions,
    forecast: list[HourlyForecastPoint],
    zone: ZoneSpec,
    rain_prob_threshold: float,
    now_dt: datetime,
) -> Iterator[_OutdoorStep]:
    """Yield the next 48 hours, correcting the forecast by how far off it is now.

    Hours without a forecast repeat the current conditions without sun or rain.
    """
    fc_now_temp, fc_now_rh, first_step_hours, current_fp, future_points = _align_forecast_to_now(
        forecast, now_dt
    )
    bias_t = clamp(current.temp_c - fc_now_temp, -6.5, 6.5) if fc_now_temp is not None else 0.0
    bias_rh = clamp(current.rh_pct - fc_now_rh, -25.0, 25.0) if fc_now_rh is not None else 0.0
    current_gust = max(current.wind_gust_kmh, current.wind_kmh)

    # The current weather state is known, so this hour's forecast condition isn't used
    is_rain = current.is_raining or (
        current_fp is not None
        and (
            current_fp.precipitation_mm > 0.1
            or current_fp.precipitation_probability >= rain_prob_threshold
        )
    )
    yield _OutdoorStep(
        start=now_dt,
        hours=first_step_hours,
        rate_pct_h=_current_outdoor_rate(current, zone, is_rain),
        is_rain=is_rain,
        rain_prob=(
            100.0
            if current.is_raining
            else current_fp.precipitation_probability
            if current_fp
            else 0.0
        ),
        forecast_dt=current_fp.dt if current_fp else now_dt,
        gust_kmh=current_gust,
    )

    elapsed_hours = first_step_hours
    for point in itertools.chain(future_points, itertools.repeat(None)):
        step_h = min(1.0, float(MAX_SIMULATION_HOURS) - elapsed_hours)
        if step_h <= 0.0:
            return
        if point is None:
            start = now_dt + timedelta(hours=elapsed_hours)
            yield _OutdoorStep(
                start=start,
                hours=step_h,
                rate_pct_h=_current_outdoor_rate(
                    replace(current, sun=0.0, is_raining=False), zone
                ),
                is_rain=False,
                rain_prob=0.0,
                forecast_dt=start,
                gust_kmh=current_gust,
            )
        else:
            weight = 0.35 + 0.65 * math.exp(-elapsed_hours / 4.0)
            rh_base = point.rh_pct if point.rh_pct is not None else current.rh_pct
            wind = max(0.0, point.wind_kmh)
            is_rain = _is_rain_point(point, rain_prob_threshold)
            yield _OutdoorStep(
                start=point.dt,
                hours=step_h,
                rate_pct_h=_outdoor_rate(
                    zone,
                    temp_c=point.temp_c + bias_t * weight,
                    rh_pct=clamp(rh_base + bias_rh * weight, 10.0, 100.0),
                    wind_kmh=wind,
                    sun=point.sun,
                    is_raining=is_rain,
                ),
                is_rain=is_rain,
                rain_prob=point.precipitation_probability,
                forecast_dt=point.dt,
                gust_kmh=max(
                    wind, point.wind_gust_kmh if point.wind_gust_kmh is not None else wind
                ),
            )
        elapsed_hours += step_h


def simulate_outdoor_drying(
    remaining_units_normal: float,
    current: OutdoorConditions,
    forecast: list[HourlyForecastPoint],
    zone: ZoneSpec,
    rain_prob_threshold: int = DEFAULT_RAIN_PROB_THRESHOLD,
    now_dt: datetime | None = None,
    load_factor: float = 1.0,
) -> OutdoorSimulationResult:
    """Simulate hour-by-hour outdoor drying for 48 hours.

    Rain makes a load in the open air wetter, as it does in advance_progress.
    If the load needs longer, the rest is estimated at the average rate of those hours.
    """
    ref_now = now_dt or (forecast[0].dt if forecast else datetime.now().astimezone())
    current_rate = _current_outdoor_rate(current, zone)
    max_gust = max(current.wind_gust_kmh, current.wind_kmh)

    if remaining_units_normal <= 0.0:
        # The load is dry but still outside, so rain can still ruin it
        if current.is_raining:
            rain = (0, ref_now, 100)
        elif zone.zone_type == ZONE_TYPE_OUTDOOR:
            rain = _first_rain_within(
                forecast, ref_now, rain_prob_threshold, DRY_LOAD_RAIN_LOOKAHEAD_HOURS
            )
        else:
            rain = None
        rain_in_hours, rain_at, rain_prob = rain or (None, None, 0)
        return OutdoorSimulationResult(
            hours=0.0,
            completed=True,
            exceeds_48h=False,
            first_rain_in_hours=rain_in_hours,
            first_rain_at=rain_at,
            first_rain_prob=rain_prob,
            max_wind_gust_kmh=max_gust,
            current_rate_pct_h=current_rate,
        )

    rem = remaining_units_normal
    elapsed_hours = 0.0
    completed = False
    first_rain_in_hours: int | None = None
    first_rain_at: datetime | None = None
    first_rain_prob = 0

    for step in _outdoor_steps(current, forecast, zone, rain_prob_threshold, ref_now):
        max_gust = max(max_gust, step.gust_kmh)
        if step.is_rain and first_rain_in_hours is None:
            first_rain_in_hours = round(elapsed_hours)
            first_rain_at = step.forecast_dt
            first_rain_prob = round(step.rain_prob)
        if step.is_rain and zone.zone_type == ZONE_TYPE_OUTDOOR:
            rem = _units_after_rain(rem, load_factor, step.hours)
        elif step.rate_pct_h > 0.0:
            if rem <= step.rate_pct_h * step.hours:
                elapsed_hours += rem / step.rate_pct_h
                completed = True
                break
            rem -= step.rate_pct_h * step.hours
        elapsed_hours += step.hours

    return OutdoorSimulationResult(
        hours=(
            elapsed_hours
            if completed
            else hours_at_rate(remaining_units_normal, (remaining_units_normal - rem) / elapsed_hours)
        ),
        completed=completed,
        exceeds_48h=not completed,
        first_rain_in_hours=first_rain_in_hours,
        first_rain_at=first_rain_at,
        first_rain_prob=first_rain_prob,
        max_wind_gust_kmh=max_gust,
        current_rate_pct_h=current_rate,
    )


def _units_after_rain(rem_units: float, load_factor: float, hours: float) -> float:
    """Return the remaining units of a normal load after rain on a load of a type."""
    progress = progress_from_remaining_units(rem_units / load_factor)
    return (
        remaining_effective_units(max(0.0, progress - _REWET_RATE_PCT_H * hours)) * load_factor
    )


def hours_at_rate(remaining_units_normal: float, rate_normal_pct_h: float) -> float:
    """Return the hours to deliver the remaining effective units at a constant rate."""
    if remaining_units_normal <= 0.0:
        return 0.0
    if rate_normal_pct_h <= 0.0:
        return MAX_ESTIMATE_HOURS
    return min(MAX_ESTIMATE_HOURS, remaining_units_normal / rate_normal_pct_h)


def ready_at(now_dt: datetime, hours: float) -> datetime | None:
    """Return when a load will be dry, or None if it practically doesn't dry."""
    return now_dt + timedelta(hours=hours) if hours < MAX_ESTIMATE_HOURS else None


def load_factor_for(load_type: str, spin_speed: float = DEFAULT_SPIN_SPEED) -> float:
    """Return how long a load takes, relative to a normal one at the default spin speed.

    Drying takes as long as there is water to remove.
    """
    return (
        LOAD_FACTORS.get(load_type, 1.0)
        * _water_after_spin(spin_speed)
        / _water_after_spin(DEFAULT_SPIN_SPEED)
    )


def _water_after_spin(spin_speed: float) -> float:
    """Return the water left in % of the dry weight, interpolated between known speeds."""
    slowest, water = WATER_AFTER_SPIN_PCT[0]
    for faster, less_water in WATER_AFTER_SPIN_PCT[1:]:
        if spin_speed <= faster:
            share = max(0.0, (spin_speed - slowest) / (faster - slowest))
            return water + (less_water - water) * share
        slowest, water = faster, less_water
    return water


def advance_progress(
    current_progress: float,
    rate_normal_pct_h: float,
    load_factor: float,
    delta_minutes: float,
    is_getting_wet: bool = False,
) -> float:
    """Advance drying progress percentage over delta_minutes using the two-phase curve."""
    progress = clamp(current_progress, 0.0, 100.0)
    if delta_minutes <= 0.0:
        return progress
    delta_hours = delta_minutes / 60.0
    if is_getting_wet:
        return max(0.0, progress - _REWET_RATE_PCT_H * delta_hours)
    u_now = remaining_effective_units(progress)
    u_next = max(0.0, u_now - (max(0.0, rate_normal_pct_h) / load_factor) * delta_hours)
    return progress_from_remaining_units(u_next)


def compute_delivered_units_step(
    rate_normal_pct_h: float,
    load_factor: float,
    delta_minutes: float,
) -> float:
    """Return effective drying units accumulated during delta_minutes."""
    if delta_minutes <= 0.0:
        return 0.0
    return (max(0.0, rate_normal_pct_h) / load_factor) * (delta_minutes / 60.0)


def advance_session(
    session: SessionState,
    rate_normal_pct_h: float,
    delta_minutes: float,
    is_getting_wet: bool = False,
) -> None:
    """Apply delta_minutes of drying, or of rain on the load, to a session."""
    load_factor = session.load.factor
    session.progress_pct = advance_progress(
        session.progress_pct,
        rate_normal_pct_h,
        load_factor,
        delta_minutes,
        is_getting_wet=is_getting_wet,
    )
    if is_getting_wet:
        _forget_undone_drying(session)
    else:
        session.delivered_units += compute_delivered_units_step(
            rate_normal_pct_h, load_factor, delta_minutes
        )


def set_back_damp_load(session: SessionState, calibration_change: float = 1.0) -> None:
    """Set back the progress of a load that is still damp, if it should be drier by now.

    The load did get all that drying, so it is kept for calibration, in units of the
    zone's factor after it changed.
    """
    all_units = (session.delivered_units + session.uncounted_units) * calibration_change
    session.progress_pct = min(session.progress_pct, STILL_DAMP_PROGRESS_PCT)
    _forget_undone_drying(session)
    session.damp_units = all_units
    session.uncounted_units = max(0.0, all_units - session.delivered_units)


def _forget_undone_drying(session: SessionState) -> None:
    """Match a load to its progress after that was set back.

    Calibration must not count drying that was undone, and the load has to dry, and be
    announced as dry, again.
    """
    session.delivered_units = TOTAL_EFFECTIVE_UNITS - remaining_effective_units(
        session.progress_pct
    )
    session.initial_units = min(session.initial_units, session.delivered_units)
    session.units_before_move = min(session.units_before_move, session.delivered_units)
    if session.progress_pct < 100.0:
        session.dry_event_sent = False


def correct_load(
    session: SessionState,
    load_type: str | None = None,
    load_size: str | None = None,
    spin_speed: int | None = None,
) -> None:
    """Change what a load is as if it had been that from the start.

    The same drying gets a thicker or wetter load less far. The progress it was started
    with was given in percent, so that stays.
    """
    old_factor = session.load.factor
    session.load_type = load_type or session.load_type
    session.load_size = load_size or session.load_size
    session.spin_speed = spin_speed or session.spin_speed
    ratio = old_factor / session.load.factor
    if ratio == 1.0:
        return
    initial = session.initial_units
    session.delivered_units = initial + (session.delivered_units - initial) * ratio
    session.units_before_move = initial + max(0.0, session.units_before_move - initial) * ratio
    session.uncounted_units *= ratio
    if session.damp_units:
        session.damp_units = initial + max(0.0, session.damp_units - initial) * ratio
    session.progress_pct = progress_from_remaining_units(
        TOTAL_EFFECTIVE_UNITS - session.delivered_units
    )
    if session.progress_pct < 100.0:
        session.dry_event_sent = False


def compute_calibration_update(
    current_factor: float,
    delivered_units: float,
    feedback: str,
    elapsed_hours: float,
    units_elsewhere: float = 0.0,
    uncounted_units: float = 0.0,
    damp_units: float = 0.0,
) -> CalibrationUpdateResult:
    """Update auto-calibration factor using censoring-safe finish feedback.

    units_elsewhere is the part of delivered_units from other zones. Feedback on a
    load that dried substantially elsewhere says little about this zone.

    uncounted_units is drying that the load got on top of delivered_units, and damp_units
    all it had got when it was last found damp.
    """
    cur = clamp(current_factor, MIN_AUTO_CALIBRATION_FACTOR, MAX_AUTO_CALIBRATION_FACTOR)
    cur_r = round(cur, 3)

    if feedback == FEEDBACK_NONE or feedback not in FEEDBACK_OPTIONS:
        return CalibrationUpdateResult(False, "no_feedback", cur_r, cur_r)

    if elapsed_hours < MIN_FEEDBACK_HOURS or delivered_units < 10.0:
        return CalibrationUpdateResult(False, "session_too_short", cur_r, cur_r)

    if units_elsewhere > delivered_units * MAX_CALIBRATION_SHARE_ELSEWHERE:
        return CalibrationUpdateResult(False, "dried_in_several_zones", cur_r, cur_r)

    ratio = delivered_units / TOTAL_EFFECTIVE_UNITS
    all_units = delivered_units + uncounted_units

    if feedback == FEEDBACK_JUST_RIGHT:
        # A dry load may have been dry for hours. Only one that was damp when it should
        # have been dry shows that the zone is slower.
        needed = min(all_units, max(TOTAL_EFFECTIVE_UNITS, damp_units * STILL_DAMP_NEED))
        implied = clamp(TOTAL_EFFECTIVE_UNITS / needed, 0.50, 1.80)
        target = cur * implied
        cand = cur + 0.25 * (target - cur)
        new_f = clamp(cand, cur * 0.88, cur * 1.12)
        new_f = clamp(new_f, MIN_AUTO_CALIBRATION_FACTOR, MAX_AUTO_CALIBRATION_FACTOR)
        return CalibrationUpdateResult(True, "just_right_adjusted", cur_r, round(new_f, 3))

    if feedback == FEEDBACK_ALREADY_DRY:
        # Left-censored: NEVER decreases factor (user may simply have checked late).
        if all_units >= TOTAL_EFFECTIVE_UNITS * 0.88:
            return CalibrationUpdateResult(False, "consistent_with_model", cur_r, cur_r)
        implied = min(1.50, TOTAL_EFFECTIVE_UNITS / delivered_units)
        target = cur * implied
        cand = cur + 0.20 * (target - cur)
        new_f = clamp(cand, cur, cur * 1.10)
        new_f = clamp(new_f, MIN_AUTO_CALIBRATION_FACTOR, MAX_AUTO_CALIBRATION_FACTOR)
        return CalibrationUpdateResult(True, "already_dry_faster", cur_r, round(new_f, 3))

    if feedback == FEEDBACK_STILL_DAMP:
        # Right-censored: NEVER increases factor (clothes still need more time).
        if ratio <= 0.88:
            return CalibrationUpdateResult(False, "consistent_with_model", cur_r, cur_r)
        implied = max(0.50, TOTAL_EFFECTIVE_UNITS / (all_units * STILL_DAMP_NEED))
        target = cur * implied
        cand = cur + 0.20 * (target - cur)
        new_f = clamp(cand, cur * 0.90, cur)
        new_f = clamp(new_f, MIN_AUTO_CALIBRATION_FACTOR, MAX_AUTO_CALIBRATION_FACTOR)
        return CalibrationUpdateResult(True, "still_damp_slower", cur_r, round(new_f, 3))

    return CalibrationUpdateResult(False, "no_feedback", cur_r, cur_r)


@dataclass(slots=True)
class MoveAlternative:
    """Estimated drying outcome if an active load is moved to another zone."""

    zone_id: str
    zone_name: str
    zone_type: str
    time_remaining_hours: float
    estimated_ready: datetime | None
    delta_hours: float
    faster: bool
    rain_risk: bool
    exceeds_48h: bool
    best_move_timing: str = "not_needed"
    best_move_at: datetime | None = None
    best_move_in_hours: float | None = None
    best_move_total_hours: float | None = None
    best_move_estimated_ready: datetime | None = None
    best_move_saving_hours: float = 0.0
    time_remaining_boost_hours: float | None = None
    estimated_ready_boost: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "zone_id": self.zone_id,
            "zone_name": self.zone_name,
            "zone_type": self.zone_type,
            "time_remaining_hours": round(self.time_remaining_hours, 1),
            "estimated_ready": self.estimated_ready.isoformat() if self.estimated_ready else None,
            "delta_hours": round(self.delta_hours, 1),
            "faster": self.faster,
            "rain_risk": self.rain_risk,
            "exceeds_48h": self.exceeds_48h,
            "best_move_timing": self.best_move_timing,
            "best_move_at": self.best_move_at.isoformat() if self.best_move_at else None,
            "best_move_in_hours": (
                round(self.best_move_in_hours, 1)
                if self.best_move_in_hours is not None
                else None
            ),
            "best_move_total_hours": (
                round(self.best_move_total_hours, 1)
                if self.best_move_total_hours is not None
                else None
            ),
            "best_move_estimated_ready": (
                self.best_move_estimated_ready.isoformat()
                if self.best_move_estimated_ready
                else None
            ),
            "best_move_saving_hours": round(self.best_move_saving_hours, 1),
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
        }


ScheduleSlot = tuple[datetime, float, float, bool]
WeeklyScheduleBlocks = dict[str, list[tuple[int, int]]]
_WEEKDAY_NAMES: tuple[str, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def build_outdoor_schedule(
    current: OutdoorConditions,
    forecast: list[HourlyForecastPoint],
    zone: ZoneSpec,
    rain_prob_threshold: int | float,
    now_dt: datetime,
) -> list[ScheduleSlot]:
    """Build time-aligned (slot_dt, step_h, rate_pct_h, is_rain) slots for an outdoor zone."""
    return [
        (step.start, step.hours, step.rate_pct_h, step.is_rain)
        for step in _outdoor_steps(current, forecast, zone, rain_prob_threshold, now_dt)
    ]


def _indoor_grid(now_dt: datetime) -> list[tuple[datetime, float]]:
    """Return the half-hour slots that all indoor schedules share, so they can be compared."""
    return [
        (now_dt + timedelta(hours=i * 0.5), 0.5) for i in range(int(MAX_INDOOR_HOURS * 2))
    ]


def build_indoor_schedule(
    rate_pct_h: float,
    now_dt: datetime,
    template_schedule: list[ScheduleSlot] | None = None,
) -> list[ScheduleSlot]:
    """Build constant-rate schedule slots for an indoor zone."""
    if template_schedule:
        return [(dt, step_h, rate_pct_h, False) for dt, step_h, _, _ in template_schedule]
    return [(dt, step_h, rate_pct_h, False) for dt, step_h in _indoor_grid(now_dt)]


def is_schedule_on_at(
    dt_utc: datetime,
    local_tz: tzinfo | None,
    weekly_blocks: WeeklyScheduleBlocks | None,
    current_on: bool,
    next_event: datetime | None = None,
) -> bool:
    """Return whether a heating schedule is active at dt_utc."""
    if weekly_blocks is not None:
        local_dt = dt_utc.astimezone(local_tz) if local_tz is not None else dt_utc
        day_name = _WEEKDAY_NAMES[local_dt.weekday()]
        sec = local_dt.hour * 3600 + local_dt.minute * 60 + local_dt.second
        return any(start_s <= sec < end_s for start_s, end_s in weekly_blocks.get(day_name, ()))
    if next_event is not None:
        return current_on if dt_utc < next_event else (not current_on)
    return current_on


def build_indoor_schedule_from_conditions(
    *,
    cond: IndoorConditions,
    calibration_factor: float,
    now_dt: datetime,
    template_schedule: list[ScheduleSlot] | None = None,
    local_tz: tzinfo | None = None,
    weekly_blocks: WeeklyScheduleBlocks | None = None,
    next_event: datetime | None = None,
    loads: Sequence[Load] = (),
) -> list[ScheduleSlot]:
    """Build drying rate slots for a room with the given loads.

    The water that leaves the loads makes the room more humid, which slows all of them
    down, until air exchange and devices remove as much. Scheduled heating changes the
    temperature.
    """
    if template_schedule is not None:
        grid = [(dt, step_h) for dt, step_h, _, _ in template_schedule]
    else:
        grid = _indoor_grid(now_dt)

    scheduled = cond.heater_active and (weekly_blocks is not None or next_event is not None)
    ah = _absolute_humidity(cond.temp_c, cond.rh_pct)
    background_ah = ah if cond.background_ah_gm3 is None else cond.background_ah_gm3
    remaining = [
        (remaining_effective_units(progress), factor, size) for progress, factor, size in loads
    ]
    hours_in_flipped_state = 0.0
    slots: list[ScheduleSlot] = []
    steady_rate: float | None = None
    saturated_ah = _absolute_humidity(cond.temp_c, 100.0)
    start_rate = _indoor_rate(cond, cond.rh_pct, calibration_factor)

    for slot_dt, step_h in grid:
        if steady_rate is not None:
            slots.append((slot_dt, step_h, steady_rate, False))
            continue
        slot_cond = cond
        if scheduled:
            mid_dt = slot_dt + timedelta(hours=step_h / 2.0)
            slot_on = is_schedule_on_at(
                mid_dt, local_tz, weekly_blocks, cond.heating_schedule_on, next_event
            )
            if slot_on == cond.heating_schedule_on:
                hours_in_flipped_state = 0.0
            else:
                hours_in_flipped_state += step_h
                if not slot_on:
                    cool_delta = 1.5 * (1.0 - math.exp(-hours_in_flipped_state / 2.5))
                    t_slot = max(14.0, cond.temp_c - cool_delta)
                else:
                    warm_delta = 1.5 * (1.0 - math.exp(-hours_in_flipped_state / 2.0))
                    t_slot = min(25.0, cond.temp_c + warm_delta)
                slot_cond = replace(cond, temp_c=t_slot, heating_schedule_on=slot_on)
            saturated_ah = _absolute_humidity(slot_cond.temp_c, 100.0)
            start_rate = _indoor_rate(slot_cond, 100.0 * ah / saturated_ah, calibration_factor)

        start_ah = ah
        evaporation_gh = (
            start_rate
            * sum(_drying_speed(units) * size for units, _, size in remaining)
            * _NORMAL_LOAD_WATER_G
            / 100.0
        )
        ah = _room_humidity_after(
            slot_cond, ah, saturated_ah, background_ah, evaporation_gh, step_h
        )
        end_rate = _indoor_rate(slot_cond, 100.0 * ah / saturated_ah, calibration_factor)
        rate = (start_rate + end_rate) / 2.0
        remaining = [
            (max(0.0, units - rate * step_h / factor), factor, size)
            for units, factor, size in remaining
        ]
        slots.append((slot_dt, step_h, rate, False))
        if not scheduled and abs(ah - start_ah) < 0.005 and not any(units for units, _, _ in remaining):
            steady_rate = end_rate
        start_rate = end_rate

    return slots


def _absolute_humidity(temp_c: float, rh_pct: float) -> float:
    """Return the water in the air in g/m³."""
    es = _MAGNUS_A * math.exp((_MAGNUS_B * temp_c) / (temp_c + _MAGNUS_C))
    return 2167.0 * es * (rh_pct / 100.0) / (temp_c + 273.15)


def _room_humidity_after(
    cond: IndoorConditions,
    ah_gm3: float,
    saturated_ah_gm3: float,
    background_ah_gm3: float,
    evaporation_gh: float,
    hours: float,
) -> float:
    """Return the absolute humidity of a room some hours later.

    Each source and sink pulls the room towards its own humidity: air exchange towards
    that without laundry, a drying device towards the lowest it reaches, and the laundry
    towards saturation, where nothing evaporates anymore.
    """
    volume_m3 = cond.room_size_m2 * _CEILING_HEIGHT_M
    air_changes = _AIR_CHANGES_WINDOW if cond.window_open else _AIR_CHANGES_CLOSED
    pulls = [(air_changes * volume_m3, background_ah_gm3)]
    lowest_ah = saturated_ah_gm3 * _LOWEST_DRIED_RH_PCT / 100.0
    if ah_gm3 > lowest_ah:
        dried_air = _DRIED_AIR_AC.get(cond.ac_mode, 0.0)
        if cond.dehumidifier_active:
            dried_air += _DRIED_AIR_DEHUMIDIFIER
        pulls.append((dried_air, lowest_ah))
    room_left = max(saturated_ah_gm3 - ah_gm3, 0.02 * saturated_ah_gm3)
    pulls.append((evaporation_gh / room_left, saturated_ah_gm3))

    total_m3h = sum(m3h for m3h, _ in pulls)
    target = sum(m3h * ah for m3h, ah in pulls) / total_m3h
    decay = math.exp(-total_m3h * hours / (volume_m3 * _MOISTURE_BUFFER))
    return target + (ah_gm3 - target) * decay


def estimate_indoor_schedule_hours(
    rem_units: float, schedule: list[ScheduleSlot]
) -> float:
    """Estimate remaining indoor drying hours over a time-varying indoor schedule."""
    if rem_units <= 0.0:
        return 0.0
    hours, _ = _simulate_schedule(rem_units, schedule, 0, outdoor_open_air=False)
    return hours


def _simulate_schedule(
    rem_units: float,
    schedule: list[ScheduleSlot],
    start_idx: int,
    outdoor_open_air: bool,
    load_factor: float = 1.0,
    slowdown: Sequence[float] = (),
) -> tuple[float, bool]:
    """Return the hours to dry from a slot on, and whether rain comes first.

    slowdown has the share of the schedule's rate that is left in each slot after the load
    arrives, because it makes the room humid.
    If the schedule ends first, the rest is estimated at its average rate.
    """
    if rem_units <= 0.0:
        return 0.0, False
    rem = rem_units
    hours = 0.0
    hit_rain = False
    for i, (_, step_h, rate_h, is_rain) in enumerate(schedule[start_idx:]):
        if i < len(slowdown):
            rate_h *= slowdown[i]
        if outdoor_open_air and is_rain:
            hit_rain = True
            rem = _units_after_rain(rem, load_factor, step_h)
        if rate_h > 0.0 and rem <= rate_h * step_h:
            return hours + rem / rate_h, hit_rain
        rem -= max(0.0, rate_h) * step_h
        hours += step_h
    total_hours = sum(step_h for _, step_h, _, _ in schedule)
    delivered = sum(max(0.0, rate_h) * step_h for _, step_h, rate_h, _ in schedule)
    average_rate = delivered / total_hours if total_hours > 0.0 else 0.0
    return min(MAX_ESTIMATE_HOURS, hours + hours_at_rate(rem, average_rate)), hit_rain


@dataclass(frozen=True, slots=True)
class StartOption:
    """A time and place to hang a new load."""

    zone_id: str
    zone_name: str
    start: datetime
    wait_hours: float  # 0 to hang it now
    drying_hours: float

    @property
    def cost(self) -> float:
        """Return the hours to compare options by. Waiting counts less than drying."""
        return self.drying_hours + WAIT_COST * self.wait_hours

    @property
    def estimated_ready(self) -> datetime:
        """Return when the load would be dry."""
        return self.start + timedelta(hours=self.drying_hours)

    def as_dict(self) -> dict[str, Any]:
        return {
            "zone_id": self.zone_id,
            "zone_name": self.zone_name,
            "now": self.wait_hours == 0.0,
            "start": self.start.isoformat(),
            "drying_hours": round(self.drying_hours, 1),
            "estimated_ready": self.estimated_ready.isoformat(),
        }


def hourly_slots(now_dt: datetime, local_tz: tzinfo) -> list[ScheduleSlot]:
    """Return the rest of this hour and the whole hours after it, for 48 hours."""
    local = now_dt.astimezone(local_tz)
    hour_start = now_dt - timedelta(
        minutes=local.minute, seconds=local.second, microseconds=local.microsecond
    )
    return [
        (now_dt, (hour_start + _HOUR - now_dt) / _HOUR, 0.0, False),
        *((hour_start + i * _HOUR, 1.0, 0.0, False) for i in range(1, MAX_SIMULATION_HOURS)),
    ]


def schedule_slowdown(
    schedule_with_load: list[ScheduleSlot], schedule_without_load: list[ScheduleSlot]
) -> list[float]:
    """Return the share of a room's drying rate that is left in each slot with one more load."""
    return [
        with_load / without_load
        for (_, _, with_load, _), (_, _, without_load, _) in zip(
            schedule_with_load, schedule_without_load, strict=True
        )
    ]


def find_start_options(
    spec: ZoneSpec,
    schedule: list[ScheduleSlot],
    load: Load,
    *,
    hours_now: float,
    known_until: datetime,
    local_tz: tzinfo,
    slowdown: Sequence[float] = (),
) -> list[StartOption]:
    """Return hanging a load in a zone now, and at the best later time.

    Either is left out if rain would reach the load. Later ones also have to be dry by
    known_until, where the forecast ends, and not start at night.
    """
    units = remaining_effective_units(load.progress_pct) * load.factor
    open_air = spec.zone_type == ZONE_TYPE_OUTDOOR
    now_dt = schedule[0][0]
    now_option: StartOption | None = None
    later: list[StartOption] = []
    for index, (start, _, _, _) in enumerate(schedule):
        if start >= known_until and index:
            break
        if index and not HANG_FROM_HOUR <= start.astimezone(local_tz).hour < HANG_UNTIL_HOUR:
            continue
        hours, rain = _simulate_schedule(
            units, schedule, index, open_air, load.factor, slowdown
        )
        if rain:
            continue
        option = StartOption(
            zone_id=spec.zone_id,
            zone_name=spec.name,
            start=start,
            wait_hours=(start - now_dt) / _HOUR,
            drying_hours=hours if index else hours_now,
        )
        if index and option.estimated_ready <= known_until:
            later.append(option)
        elif not index and hours_now < MAX_ESTIMATE_HOURS:
            now_option = option
    best_later = min(later, key=lambda option: option.cost, default=None)
    return [option for option in (now_option, best_later) if option is not None]


def choose_start(options: Iterable[StartOption]) -> StartOption | None:
    """Return the best option. Waiting has to be clearly better than hanging it now."""
    ranked = sorted(options, key=lambda option: option.cost)
    if not ranked:
        return None
    now = next((option for option in ranked if option.wait_hours == 0.0), None)
    if now is not None and now.cost - ranked[0].cost < MIN_WAIT_GAIN_HOURS:
        return now
    return ranked[0]


def _optimize_move_timing(
    *,
    rem_units: float,
    stay_hours: float,
    src_schedule: list[ScheduleSlot],
    dst_schedule: list[ScheduleSlot],
    dst_open_air: bool,
    src_open_air: bool,
    now_dt: datetime,
    load_factor: float,
    dst_slowdown: Sequence[float] = (),
) -> tuple[str, datetime | None, float | None, float | None, datetime | None, float]:
    if not src_schedule or not dst_schedule:
        return "not_needed", None, None, None, None, 0.0

    rem_src = rem_units
    elapsed_src = 0.0
    total_0: float | None = None
    best_k: int | None = None
    best_total: float | None = None
    best_elapsed: float | None = None
    best_dt: datetime | None = None
    src_faster_now = src_schedule[0][2] > dst_schedule[0][2]

    max_k = min(len(src_schedule), len(dst_schedule))
    for k in range(max_k):
        if rem_src <= 0.0 or elapsed_src >= stay_hours:
            break
        hrs_dst, dst_rain = _simulate_schedule(
            rem_src, dst_schedule, k, dst_open_air, load_factor, dst_slowdown
        )
        total_k = elapsed_src + hrs_dst
        if not (dst_open_air and dst_rain):
            if k == 0:
                total_0 = total_k
            if best_k is None:
                best_k = k
                best_total = total_k
                best_elapsed = elapsed_src
                best_dt = src_schedule[k][0]
            elif best_k == 0 and src_faster_now:
                if total_0 is not None and total_k <= total_0 - 0.05:
                    best_k = k
                    best_total = total_k
                    best_elapsed = elapsed_src
                    best_dt = src_schedule[k][0]
            elif best_total is not None:
                tie_tol = 0.02 if src_faster_now else 0.10
                if total_k < best_total - tie_tol:
                    best_k = k
                    best_total = total_k
                    best_elapsed = elapsed_src
                    best_dt = src_schedule[k][0]
        _, step_h, rate_h, is_rain = src_schedule[k]
        if src_open_air and is_rain:
            rem_src = _units_after_rain(rem_src, load_factor, step_h)
        else:
            rem_src = max(0.0, rem_src - max(0.0, rate_h) * step_h)
        elapsed_src += step_h

    if best_k is None or best_total is None or best_elapsed is None:
        return "not_needed", None, None, None, None, 0.0

    _, src_rains = _simulate_schedule(rem_units, src_schedule, 0, src_open_air, load_factor)
    saving = round(stay_hours - best_total, 1)
    if saving < 0.3 and not src_rains:
        return "not_needed", None, None, None, None, 0.0

    if best_k == 0 or (
        total_0 is not None and not src_faster_now and total_0 <= best_total + 0.15
    ):
        use_tot = total_0 if total_0 is not None else best_total
        return (
            "now",
            now_dt,
            0.0,
            round(use_tot, 1),
            now_dt + timedelta(hours=use_tot),
            max(0.0, round(stay_hours - use_tot, 1)),
        )

    return (
        "later",
        best_dt,
        round(best_elapsed, 1),
        round(best_total, 1),
        now_dt + timedelta(hours=best_total),
        max(0.0, saving),
    )


def compute_move_alternative_indoor(
    *,
    dst_spec: ZoneSpec,
    dst_rate_pct_h: float,
    progress_pct: float,
    load_factor: float,
    current_remaining_hours: float,
    now_dt: datetime,
    src_schedule: list[ScheduleSlot] | None = None,
    src_open_air: bool = False,
    dst_schedule: list[ScheduleSlot] | None = None,
    dst_boost_schedule: list[ScheduleSlot] | None = None,
    dst_schedule_without_load: list[ScheduleSlot] | None = None,
) -> MoveAlternative:
    """Estimate remaining time and best move hour if a load moves to an indoor zone.

    dst_schedule is for a move now. Until a later move, the room stays as in
    dst_schedule_without_load, which has the same slots.
    """
    rem_units = remaining_effective_units(progress_pct) * load_factor
    if dst_schedule is not None:
        alt_hours_raw = estimate_indoor_schedule_hours(rem_units, dst_schedule)
    else:
        alt_hours_raw = hours_at_rate(rem_units, dst_rate_pct_h)
    alt_hours = round(alt_hours_raw, 1)
    delta = round(alt_hours - current_remaining_hours, 1)
    faster = delta <= -0.3

    boost_hours: float | None = None
    boost_ready: datetime | None = None
    if dst_boost_schedule is not None and progress_pct < 100.0:
        boost_raw = estimate_indoor_schedule_hours(rem_units, dst_boost_schedule)
        boost_hours = round(boost_raw, 1)
        boost_ready = ready_at(now_dt, boost_raw)

    if src_schedule is not None:
        eff_dst_sched = (
            dst_schedule
            if dst_schedule is not None
            else build_indoor_schedule(dst_rate_pct_h, now_dt, template_schedule=src_schedule)
        )
        slowdown: list[float] = []
        if dst_schedule_without_load is not None:
            slowdown = schedule_slowdown(eff_dst_sched, dst_schedule_without_load)
            eff_dst_sched = dst_schedule_without_load
        bm_timing, bm_at, bm_in, bm_tot, bm_ready, bm_sav = _optimize_move_timing(
            rem_units=rem_units,
            stay_hours=current_remaining_hours,
            src_schedule=src_schedule,
            dst_schedule=eff_dst_sched,
            dst_open_air=False,
            src_open_air=src_open_air,
            now_dt=now_dt,
            load_factor=load_factor,
            dst_slowdown=slowdown,
        )
    elif faster:
        bm_timing = "now"
        bm_at = now_dt
        bm_in = 0.0
        bm_tot = alt_hours
        bm_ready = now_dt + timedelta(hours=alt_hours_raw)
        bm_sav = round(-delta, 1)
    else:
        bm_timing = "not_needed"
        bm_at = None
        bm_in = None
        bm_tot = None
        bm_ready = None
        bm_sav = 0.0

    return MoveAlternative(
        zone_id=dst_spec.zone_id,
        zone_name=dst_spec.name,
        zone_type=dst_spec.zone_type,
        time_remaining_hours=alt_hours,
        estimated_ready=ready_at(now_dt, alt_hours_raw),
        delta_hours=delta,
        faster=faster,
        rain_risk=False,
        exceeds_48h=False,
        best_move_timing=bm_timing,
        best_move_at=bm_at,
        best_move_in_hours=bm_in,
        best_move_total_hours=bm_tot,
        best_move_estimated_ready=bm_ready,
        best_move_saving_hours=bm_sav,
        time_remaining_boost_hours=boost_hours,
        estimated_ready_boost=boost_ready,
    )


def compute_move_alternative_outdoor(
    *,
    dst_spec: ZoneSpec,
    dst_current: OutdoorConditions,
    forecast: list[HourlyForecastPoint],
    progress_pct: float,
    load_factor: float,
    current_remaining_hours: float,
    rain_prob_threshold: float,
    now_dt: datetime,
    src_schedule: list[ScheduleSlot] | None = None,
    src_open_air: bool = False,
    src_indoor_rate: float | None = None,
) -> MoveAlternative:
    """Estimate remaining time and best move hour if a load moves to an outdoor zone."""
    rem_units = remaining_effective_units(progress_pct) * load_factor
    sim = simulate_outdoor_drying(
        remaining_units_normal=rem_units,
        current=dst_current,
        forecast=forecast,
        zone=dst_spec,
        rain_prob_threshold=rain_prob_threshold,
        now_dt=now_dt,
        load_factor=load_factor,
    )
    alt_hours = round(sim.hours, 1)
    rain_soon = not dst_current.is_raining and sim.rain_expected
    alt_rain_risk = (
        dst_current.is_raining or rain_soon
    ) and dst_spec.zone_type == ZONE_TYPE_OUTDOOR
    delta = round(alt_hours - current_remaining_hours, 1)
    faster = delta <= -0.3

    dst_sched = build_outdoor_schedule(dst_current, forecast, dst_spec, rain_prob_threshold, now_dt)
    eff_src_sched = src_schedule
    eff_src_open_air = src_open_air
    if eff_src_sched is None and src_indoor_rate is not None:
        eff_src_sched = build_indoor_schedule(src_indoor_rate, now_dt, template_schedule=dst_sched)
        eff_src_open_air = False

    if eff_src_sched is not None:
        bm_timing, bm_at, bm_in, bm_tot, bm_ready, bm_sav = _optimize_move_timing(
            rem_units=rem_units,
            stay_hours=current_remaining_hours,
            src_schedule=eff_src_sched,
            dst_schedule=dst_sched,
            dst_open_air=dst_spec.zone_type == ZONE_TYPE_OUTDOOR,
            src_open_air=eff_src_open_air,
            now_dt=now_dt,
            load_factor=load_factor,
        )
    elif faster and not alt_rain_risk:
        bm_timing = "now"
        bm_at = now_dt
        bm_in = 0.0
        bm_tot = alt_hours
        bm_ready = (now_dt + timedelta(hours=sim.hours)) if not sim.exceeds_48h else None
        bm_sav = round(-delta, 1)
    else:
        bm_timing = "not_needed"
        bm_at = None
        bm_in = None
        bm_tot = None
        bm_ready = None
        bm_sav = 0.0

    return MoveAlternative(
        zone_id=dst_spec.zone_id,
        zone_name=dst_spec.name,
        zone_type=dst_spec.zone_type,
        time_remaining_hours=alt_hours,
        estimated_ready=(now_dt + timedelta(hours=sim.hours)) if not sim.exceeds_48h else None,
        delta_hours=delta,
        faster=faster,
        rain_risk=alt_rain_risk,
        exceeds_48h=sim.exceeds_48h,
        best_move_timing=bm_timing,
        best_move_at=bm_at,
        best_move_in_hours=bm_in,
        best_move_total_hours=bm_tot,
        best_move_estimated_ready=bm_ready,
        best_move_saving_hours=bm_sav,
    )
