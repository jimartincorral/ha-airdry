"""When and where to hang the next load."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from custom_components.airdry.const import DOMAIN

from .common import FakeWeather, set_room, setup_hub, zone, zone_data, zone_id

MADRID = ZoneInfo("Europe/Madrid")
EVENING = datetime(2026, 12, 20, 18, 0, tzinfo=MADRID)


@pytest.fixture(autouse=True)
async def _winter_in_madrid(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_update(latitude=40.4, longitude=-3.7, time_zone="Europe/Madrid")
    freezer.move_to(EVENING)
    weather.temperature = 9.0
    weather.humidity = 80.0
    weather.sky = "sunny"
    weather.set_state("sunny")


def _best_time(hass: HomeAssistant) -> State:
    return hass.states.get("sensor.airdry_best_time_to_hang")


def _is_good_time(hass: HomeAssistant) -> str:
    return hass.states.get("binary_sensor.airdry_good_time_to_hang").state


async def test_wait_for_the_morning(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(
        hass,
        zone("Terrace", "outdoor"),
        zone("Laundry", "indoor", **set_room(hass, humidity=65.0)),
    )
    best = _best_time(hass)
    morning = dt_util.parse_datetime(best.state)
    assert EVENING + timedelta(hours=13) <= morning <= EVENING + timedelta(hours=17)
    assert best.attributes["zone_name"] == "Terrace"
    assert best.attributes["zone_id"] == zone_id(entry, "Terrace")
    assert best.attributes["drying_hours"] + 1 < best.attributes["drying_hours_now"]
    assert _is_good_time(hass) == "off"
    options = {option["zone_name"]: option for option in best.attributes["zones"]}
    assert options["Terrace"]["now"] is False
    # Waiting changes nothing in an empty room
    assert options["Laundry"]["now"] is True
    assert (
        options["Laundry"]["drying_hours"] == zone_data(entry, "Laundry").estimate_normal_hours
    )

    # Once it's that time, it stays that time while it's a good one
    freezer.move_to(morning)
    await entry.runtime_data.async_refresh()
    assert _is_good_time(hass) == "on"
    since = _best_time(hass).state
    assert dt_util.parse_datetime(since) == morning
    freezer.tick(timedelta(minutes=30))
    await entry.runtime_data.async_refresh()
    assert _is_good_time(hass) == "on"
    assert _best_time(hass).state == since
    ready = dt_util.parse_datetime(_best_time(hass).attributes["estimated_ready"])
    drying_hours = (ready - dt_util.utcnow()) / timedelta(hours=1)
    assert _best_time(hass).attributes["drying_hours"] == pytest.approx(drying_hours, abs=0.06)


async def test_rain(hass: HomeAssistant, weather: FakeWeather) -> None:
    weather.rain_hours = set(range(48))
    weather.set_state("rainy")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    assert _best_time(hass).state == "unknown"
    assert _best_time(hass).attributes["zones"] == []
    assert _is_good_time(hass) == "off"

    # Dry again tomorrow morning
    weather.rain_hours = set(range(12))
    result = await hass.services.async_call(
        DOMAIN, "evaluate", {}, blocking=True, return_response=True
    )
    best = result["best_start"]
    assert best["zone_id"] == zone_id(entry, "Terrace")
    assert best["now"] is False
    assert dt_util.parse_datetime(best["start"]) >= EVENING + timedelta(hours=12)
    assert result["zones"][0]["best_start"] == best
    assert _best_time(hass).attributes["drying_hours_now"] is None


async def test_without_forecast(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """The weather later is unknown then, so AirDry doesn't say to wait for it."""
    weather.forecast_available = False
    entry = await setup_hub(hass, zone("Porch", "outdoor_covered"))
    # It still waits for the weather to start up
    assert _is_good_time(hass) == "unavailable"
    assert _best_time(hass).state == "unknown"
    freezer.tick(timedelta(minutes=5))
    await entry.runtime_data.async_refresh()
    assert _is_good_time(hass) == "on"


async def test_room_that_is_in_use(hass: HomeAssistant, weather: FakeWeather) -> None:
    """The next load dries faster once the one that hangs there is dry."""
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass)))
    alone = _best_time(hass).attributes["drying_hours"]
    assert _is_good_time(hass) == "on"

    await entry.runtime_data.async_start_drying("Laundry")

    best = _best_time(hass)
    assert _is_good_time(hass) == "off"
    assert best.attributes["drying_hours_now"] > alone * 1.3
    assert best.attributes["drying_hours"] == pytest.approx(alone, rel=0.1)
    ready = zone_data(entry, "Laundry").estimated_ready
    assert dt_util.parse_datetime(best.state) >= ready - timedelta(hours=4)


async def test_best_start_of_all_hubs(hass: HomeAssistant, weather: FakeWeather) -> None:
    damp = set_room(hass, "cabin", temperature=12.0, humidity=80.0)
    await setup_hub(hass, zone("Cabin", "indoor", **damp))
    home = await setup_hub(hass, zone("Terrace", "outdoor"))

    async def _evaluate(**data: Any) -> dict[str, Any]:
        return await hass.services.async_call(
            DOMAIN, "evaluate", data, blocking=True, return_response=True
        )

    merged = await _evaluate()
    assert merged["best_start"]["zone_name"] == "Terrace"
    assert merged["best_start"] == (await _evaluate(entry_id=home.entry_id))["best_start"]
