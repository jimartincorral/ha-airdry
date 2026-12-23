"""Convert Home Assistant readings to the metric units used by the drying model."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    UnitOfPrecipitationDepth,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.util.unit_conversion import (
    BaseUnitConverter,
    DistanceConverter,
    SpeedConverter,
    TemperatureConverter,
)
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

# Weather value -> (unit attribute, converter, metric unit, US customary unit).
# Hourly forecasts use the same units as the attributes of their weather entity.
_WEATHER_UNITS: dict[str, tuple[str, type[BaseUnitConverter], str, str]] = {
    "temperature": (
        "temperature_unit",
        TemperatureConverter,
        UnitOfTemperature.CELSIUS,
        UnitOfTemperature.FAHRENHEIT,
    ),
    "wind_speed": (
        "wind_speed_unit",
        SpeedConverter,
        UnitOfSpeed.KILOMETERS_PER_HOUR,
        UnitOfSpeed.MILES_PER_HOUR,
    ),
    "wind_gust_speed": (
        "wind_speed_unit",
        SpeedConverter,
        UnitOfSpeed.KILOMETERS_PER_HOUR,
        UnitOfSpeed.MILES_PER_HOUR,
    ),
    "precipitation": (
        "precipitation_unit",
        DistanceConverter,
        UnitOfPrecipitationDepth.MILLIMETERS,
        UnitOfPrecipitationDepth.INCHES,
    ),
}


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def weather_value(
    hass: HomeAssistant,
    entity_attributes: Mapping[str, Any],
    values: Mapping[str, Any],
    key: str,
) -> float | None:
    """Return a weather or forecast value in °C, km/h, or mm (others unchanged).

    entity_attributes are those of the weather entity, which name the units.
    """
    value = _float_or_none(values.get(key))
    if value is None or key not in _WEATHER_UNITS:
        return value
    unit_attr, converter, metric_unit, us_unit = _WEATHER_UNITS[key]
    default_unit = us_unit if hass.config.units is US_CUSTOMARY_SYSTEM else metric_unit
    unit = entity_attributes.get(unit_attr, default_unit)
    if unit not in converter.VALID_UNITS:
        return value
    return converter.convert(value, unit, metric_unit)


def sensor_value(state: State) -> float | None:
    """Return a numeric sensor state, with temperatures converted to °C."""
    value = _float_or_none(state.state)
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if value is None or unit not in TemperatureConverter.VALID_UNITS:
        return value
    return TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS)


def climate_to_celsius(hass: HomeAssistant, value: Any) -> float | None:
    """Convert a climate entity temperature, reported in the system unit, to °C."""
    temperature = _float_or_none(value)
    if temperature is None:
        return None
    return TemperatureConverter.convert(
        temperature, hass.config.units.temperature_unit, UnitOfTemperature.CELSIUS
    )


def celsius_to_climate(hass: HomeAssistant, value: float) -> float:
    """Convert °C to the system unit that climate actions expect."""
    unit = hass.config.units.temperature_unit
    if unit == UnitOfTemperature.CELSIUS:
        return value
    # Thermostats in °F are commonly set in whole degrees
    return round(TemperatureConverter.convert(value, UnitOfTemperature.CELSIUS, unit))
