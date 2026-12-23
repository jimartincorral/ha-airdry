"""Estimates and recommendations that compare zones or look far ahead."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airdry.physics import TOTAL_EFFECTIVE_UNITS

from .common import FakeWeather, advance, set_room, setup_hub, zone, zone_data

# Schedule helpers from YAML keep a timer running
schedule_helper = pytest.mark.parametrize("expected_lingering_timers", [True])
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@pytest.fixture
def damp_weather(weather: FakeWeather) -> FakeWeather:
    """Provide weather in which laundry on a porch needs days to dry."""
    weather.temperature = 6.0
    weather.humidity = 93.0
    weather.wind_speed = 2.0
    weather.set_state("cloudy")
    return weather


async def _porch_and_garage(hass: HomeAssistant) -> MockConfigEntry:
    garage = set_room(hass, "garage", temperature=8.0, humidity=84.0)
    return await setup_hub(
        hass,
        zone("Porch", "outdoor_covered", wind_exposure="sheltered", sun_exposure="shade"),
        zone("Garage", "indoor", **garage),
    )


async def test_very_slow_outdoor_zone_is_not_the_best(
    hass: HomeAssistant, damp_weather: FakeWeather
) -> None:
    """A zone that needs more than the 48 forecast hours isn't treated as 48 hours."""
    entry = await _porch_and_garage(hass)
    coordinator = entry.runtime_data
    porch, garage = zone_data(entry, "Porch"), zone_data(entry, "Garage")
    assert porch.exceeds_48h
    assert 48 < garage.estimate_normal_hours < 72
    assert porch.estimate_normal_hours > garage.estimate_normal_hours
    assert coordinator.data.best_zone_name == "Garage"

    await coordinator.async_start_drying("Garage")
    move_out = zone_data(entry, "Garage").sessions[0].move_alternatives[0]
    assert not move_out.faster
    assert move_out.best_move_timing == "not_needed"

    await coordinator.async_move_drying("Porch", from_zone="Garage")
    move_in = zone_data(entry, "Porch").sessions[0].move_alternatives[0]
    assert move_in.faster
    assert move_in.best_move_timing == "now"


async def test_ready_time_beyond_the_forecast_is_stable(
    hass: HomeAssistant, damp_weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _porch_and_garage(hass)
    await entry.runtime_data.async_start_drying("Porch")
    before = zone_data(entry, "Porch").estimated_ready

    await advance(hass, freezer, entry, 12 * 60)

    after = zone_data(entry, "Porch").estimated_ready
    assert before is not None
    assert after is not None
    assert abs(after - before) < timedelta(hours=2)


async def test_no_ready_time_if_laundry_does_not_dry(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    weather.humidity = 100.0
    weather.rain_hours = set(range(48))
    weather.set_state("rainy")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")
    # Another load that is dry already doesn't hide it
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=100)

    terrace = zone_data(entry, "Terrace")
    assert terrace.estimated_ready is None
    assert terrace.time_remaining_hours > 48


def _heated_room(hass: HomeAssistant, key: str, **room: Any) -> dict[str, Any]:
    hass.states.async_set(f"climate.{key}", "heat", {"temperature": 25.0})
    return {**set_room(hass, key, **room), "heater_entities": [f"climate.{key}"]}


async def _heating_schedule(hass: HomeAssistant, start: str, end: str) -> str:
    """Create a real schedule helper with the same block every day."""
    blocks = {day: [{"from": start, "to": end}] for day in _DAYS}
    assert await async_setup_component(
        hass, "schedule", {"schedule": {"heating": {"name": "Heating", **blocks}}}
    )
    await hass.async_block_till_done()
    return "schedule.heating"


@schedule_helper
@pytest.mark.parametrize("end", ["23:59:00", "24:00:00"])
async def test_heating_until_midnight(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, end: str
) -> None:
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-01-12T12:00:00+00:00")
    schedule = await _heating_schedule(hass, "00:00:00", end)
    entry = await setup_hub(
        hass,
        zone("Laundry", "indoor", **_heated_room(hass, "laundry")),
        heating_schedule_entity=schedule,
    )
    laundry = zone_data(entry, "Laundry")

    # Heating is on all day, so the current rate lasts until the load is dry
    assert laundry.estimate_normal_hours == pytest.approx(
        TOTAL_EFFECTIVE_UNITS / laundry.rate_pct_h, abs=0.1
    )


@schedule_helper
async def test_best_time_to_move_between_rooms(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """The room with scheduled heating becomes the better one when heating starts."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-01-12T06:00:00+00:00")
    schedule = await _heating_schedule(hass, "12:00:00", "23:00:00")
    entry = await setup_hub(
        hass,
        zone("Hall", "indoor", **set_room(hass, "hall", temperature=20.0, humidity=55.0)),
        zone("Bath", "indoor", **_heated_room(hass, "bath", temperature=20.0, humidity=62.0)),
        heating_schedule_entity=schedule,
    )
    await entry.runtime_data.async_start_drying("Hall", load_type="heavy")

    move = zone_data(entry, "Hall").sessions[0].move_alternatives[0]

    assert move.best_move_timing == "later"
    heating_starts = dt_util.parse_datetime("2026-01-12T12:00:00+00:00")
    assert abs(move.best_move_at - heating_starts) <= timedelta(minutes=30)


async def test_fallback_weather_does_not_override_the_primary(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    fallback = FakeWeather(hass, "weather.backup")
    fallback.set_state("rainy")
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), fallback_weather_entity="weather.backup"
    )
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=40)
    await advance(hass, freezer, entry, 60)
    terrace = zone_data(entry, "Terrace")
    assert terrace.progress_pct > 40
    assert terrace.status == "drying"

    # It is still used while the primary is unavailable
    weather.set_state("unavailable")
    await advance(hass, freezer, entry, 10)
    assert zone_data(entry, "Terrace").status == "rain_alert"
