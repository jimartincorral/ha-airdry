"""Outdoor estimates with the forecasts of different weather providers."""

from __future__ import annotations

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant

from custom_components.airdry.coordinator import ZoneRuntimeData

from .common import FakeWeather, setup_hub, zone, zone_data

# Noon and midnight at the test instance's location, San Diego
NOON = "2026-06-21 20:00:00+00:00"
MIDNIGHT = "2026-06-21 08:00:00+00:00"


async def _terrace(hass: HomeAssistant, weather: FakeWeather, condition: str) -> ZoneRuntimeData:
    """Return the terrace in some weather, now and in the forecast."""
    if condition != "unknown":
        weather.sky = condition
    weather.set_state(condition)
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    terrace = zone_data(entry, "Terrace")
    assert await hass.config_entries.async_remove(entry.entry_id)
    return terrace


async def test_uv_index_of_a_clear_sky(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """Met.no reports the UV index of a clear sky, also when it's cloudy."""
    freezer.move_to(NOON)
    weather.uv_index = 9.0
    weather.cloud_coverage = 0
    clear = await _terrace(hass, weather, "sunny")
    weather.cloud_coverage = 100
    cloudy = await _terrace(hass, weather, "cloudy")

    assert cloudy.rate_pct_h < clear.rate_pct_h * 0.8
    assert cloudy.estimate_normal_hours > clear.estimate_normal_hours * 1.2


async def test_provider_without_uv_index(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOON)
    zones = [await _terrace(hass, weather, sky) for sky in ("sunny", "partlycloudy", "cloudy")]
    rates = [terrace.rate_pct_h for terrace in zones]
    hours = [terrace.estimate_normal_hours for terrace in zones]
    assert rates == sorted(rates, reverse=True)
    assert rates[0] > rates[2] * 1.2
    assert hours == sorted(hours)
    assert hours[2] > hours[0] * 1.2


@pytest.mark.parametrize("uv_index", [None, 9.0])
async def test_no_sun_at_night(
    hass: HomeAssistant,
    weather: FakeWeather,
    freezer: FrozenDateTimeFactory,
    uv_index: float | None,
) -> None:
    freezer.move_to(MIDNIGHT)
    weather.uv_index = uv_index
    clear = await _terrace(hass, weather, "sunny")
    cloudy = await _terrace(hass, weather, "cloudy")
    assert clear.rate_pct_h == cloudy.rate_pct_h


@pytest.mark.parametrize("condition", ["cloudy", "unknown"])
async def test_forecast_every_three_hours(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, condition: str
) -> None:
    """OpenWeatherMap's free plan has a point every 3 hours, the first one in the future.

    It has no current weather either.
    """
    freezer.move_to(NOON)
    weather.temperature, weather.humidity = 12.0, 80.0
    weather.rain_hours = set(range(9, 15))
    hourly = await _terrace(hass, weather, "cloudy")
    weather.forecast_hours = range(3, 120, 3)
    three_hourly = await _terrace(hass, weather, condition)

    assert three_hourly.advice.primary_code == "avoid_rain"
    assert three_hourly.advice.items[0].params["in_hours"] == 9
    assert three_hourly.rain_expected_at == hourly.rain_expected_at
    assert three_hourly.estimate_normal_hours == pytest.approx(
        hourly.estimate_normal_hours, rel=0.02
    )


async def test_forecast_that_starts_in_the_past(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """Past hours don't take the place of coming ones."""
    freezer.move_to(NOON)
    weather.temperature, weather.humidity = 12.0, 80.0
    weather.rain_hours = {9}
    expected = await _terrace(hass, weather, "cloudy")
    weather.forecast_hours = range(-44, 48)
    terrace = await _terrace(hass, weather, "cloudy")
    assert expected.rain_expected_at is not None
    assert terrace.rain_expected_at == expected.rain_expected_at


async def test_weather_unavailable_uses_the_sun_of_the_last_forecast(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOON)
    weather.sky = "sunny"
    weather.set_state("sunny")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    before = entry.runtime_data.data.outdoor_conditions.uv_index
    weather.set_state("unavailable")
    await entry.runtime_data.async_refresh()
    after = entry.runtime_data.data.outdoor_conditions.uv_index
    assert before > 5.0
    assert after == pytest.approx(before, rel=0.05)
