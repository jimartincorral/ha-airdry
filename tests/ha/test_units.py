"""Readings in any Home Assistant unit must give the same drying estimates."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import async_mock_service

from .common import FakeWeather, set_room, setup_hub, zone, zone_data


async def test_fahrenheit_room_sensor(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(
        hass,
        zone("Celsius", "indoor", **set_room(hass, "c", 20)),
        zone("Fahrenheit", "indoor", **set_room(hass, "f", 68, unit="°F")),
    )
    celsius = zone_data(entry, "Celsius")
    fahrenheit = zone_data(entry, "Fahrenheit")

    assert fahrenheit.psychrometrics.temp_c == pytest.approx(20.0)
    assert fahrenheit.estimate_normal_hours == celsius.estimate_normal_hours


@pytest.mark.parametrize(
    "units",
    [
        {"temperature_unit": "°F", "wind_speed_unit": "mph", "precipitation_unit": "in"},
        {"temperature_unit": "°C", "wind_speed_unit": "m/s", "precipitation_unit": "mm"},
        {},  # Entity without unit attributes on a US customary system
    ],
    ids=["us", "metres-per-second", "system-default"],
)
async def test_weather_units(
    hass: HomeAssistant, weather: FakeWeather, units: dict[str, str]
) -> None:
    metric = await setup_hub(hass, zone("Terrace", "outdoor"))
    expected = zone_data(metric, "Terrace")
    assert await hass.config_entries.async_remove(metric.entry_id)

    if units.get("wind_speed_unit") == "m/s":
        weather.wind_speed = 10 / 3.6
    else:
        weather.temperature, weather.wind_speed = 68.0, 10 / 1.609344
        hass.config.units = US_CUSTOMARY_SYSTEM
    weather.units = units
    weather.set_state("cloudy")
    converted = zone_data(await setup_hub(hass, zone("Terrace", "outdoor")), "Terrace")

    assert converted.psychrometrics.temp_c == pytest.approx(20.0)
    assert converted.max_wind_gust_kmh == expected.max_wind_gust_kmh
    assert converted.estimate_normal_hours == expected.estimate_normal_hours


async def test_forecast_rain_in_inches(hass: HomeAssistant, weather: FakeWeather) -> None:
    """0.05 in is 1.3 mm of rain, not 0.05 mm."""
    weather.units = {"precipitation_unit": "in"}
    weather.precipitation = 0.05
    weather.set_state("cloudy")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))

    assert zone_data(entry, "Terrace").advice.rain_risk


async def test_radiator_target_uses_system_unit(hass: HomeAssistant, weather: FakeWeather) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    weather.temperature = 41.0
    weather.set_state("cloudy")
    # Already heating towards 69.8 °F (21 °C), which is below the 23 °C AirDry suggests
    hass.states.async_set("climate.radiator", "heat", {"temperature": 69.8})
    entry = await setup_hub(
        hass,
        zone(
            "Laundry",
            "indoor",
            heater_entities=["climate.radiator"],
            **set_room(hass, temperature=64.4, humidity=50, unit="°F"),
        ),
    )
    async_mock_service(hass, "climate", "set_hvac_mode")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")

    await entry.runtime_data.async_apply_recommended_action("Laundry", "heating_up")

    assert set_temperature[0].data["temperature"] == 73
