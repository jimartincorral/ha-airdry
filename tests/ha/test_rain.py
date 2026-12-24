"""Rain alerts for loads that hang outside."""

from __future__ import annotations

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_capture_events

from .common import (
    FakeWeather,
    advance,
    advance_until_dry,
    setup_hub,
    zone,
    zone_data,
)


@pytest.fixture(autouse=True)
def _morning(freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to("2026-06-10 09:00:00+00:00")


async def test_dry_load_still_outside_gets_rain_alert(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    alerts = async_capture_events(hass, "airdry_rain_alert")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=99.9)
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await advance(hass, freezer, entry, 20)  # Refreshes the forecast cache
    assert zone_data(entry, "Terrace").status == "dry"

    # Visible as advice well ahead, announced within two hours
    weather.rain_hours = {5, 6}
    await advance(hass, freezer, entry, 20)
    terrace = zone_data(entry, "Terrace")
    assert terrace.status == "rain_alert"
    assert terrace.advice.primary_code == "bring_inside_rain_soon"
    assert terrace.rain_expected_at is not None
    assert not alerts

    weather.rain_hours = {1, 2}
    await advance(hass, freezer, entry, 20)
    assert len(alerts) == 1
    assert alerts[0].data["raining_now"] is False


async def test_dry_load_ignores_distant_rain_and_covered_zones(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    weather.rain_hours = {20}
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Porch", "outdoor_covered")
    )
    for name in ("Terrace", "Porch"):
        await entry.runtime_data.async_start_drying(name, initial_progress=100)
    assert zone_data(entry, "Terrace").status == "dry"

    weather.rain_hours = {1}
    await advance(hass, freezer, entry, 20)
    assert zone_data(entry, "Terrace").status == "rain_alert"
    assert zone_data(entry, "Porch").status == "dry"


async def test_dry_load_at_risk_outranks_a_wet_one(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """One load finishes before the rain, the other is dry and still outside."""
    weather.rain_hours = {3}
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=90)
    assert zone_data(entry, "Terrace").status == "drying"

    await entry.runtime_data.async_start_drying("Terrace", initial_progress=100)
    assert zone_data(entry, "Terrace").status == "rain_alert"


async def test_second_shower_alerts_again(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    alerts = async_capture_events(hass, "airdry_rain_alert")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")

    weather.set_state("rainy")
    await advance(hass, freezer, entry, 30)
    assert len(alerts) == 1

    # A short break belongs to the same wet spell
    weather.set_state("cloudy")
    await advance(hass, freezer, entry, 30)
    weather.set_state("rainy")
    await advance(hass, freezer, entry, 30)
    assert len(alerts) == 1

    weather.set_state("cloudy")
    await advance(hass, freezer, entry, 90)
    weather.set_state("rainy")
    await advance(hass, freezer, entry, 30)
    assert len(alerts) == 2


async def test_load_rained_on_after_drying_is_announced_again(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    dry = async_capture_events(hass, "airdry_estimated_dry")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=95)
    await advance_until_dry(hass, freezer, entry, "Terrace")
    assert len(dry) == 1

    weather.set_state("rainy")
    await advance(hass, freezer, entry, 60)
    assert zone_data(entry, "Terrace").progress_pct < 100
    weather.set_state("cloudy")
    await advance_until_dry(hass, freezer, entry, "Terrace")
    assert len(dry) == 2


async def test_empty_zone_is_not_told_to_bring_laundry_inside(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Porch", "outdoor_covered"))

    def _codes(name: str) -> set[str]:
        return {item.code for item in zone_data(entry, name).advice.items}

    weather.rain_hours = {1, 2}
    await advance(hass, freezer, entry, 20)
    assert zone_data(entry, "Terrace").advice.primary_code == "avoid_rain"
    weather.set_state("rainy")
    await advance(hass, freezer, entry, 20)
    assert zone_data(entry, "Terrace").advice.primary_code == "avoid_rain"
    assert hass.states.get("binary_sensor.terrace_rain_risk").state == "on"
    for name in ("Terrace", "Porch"):
        assert not {code for code in _codes(name) if code.startswith("bring_inside")}

    await entry.runtime_data.async_start_drying("Terrace")
    assert zone_data(entry, "Terrace").advice.primary_code == "bring_inside_rain_now"
    assert "avoid_rain" not in _codes("Terrace")
