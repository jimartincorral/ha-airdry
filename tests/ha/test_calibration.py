"""Auto-calibration must only learn from drying that happened in the zone."""

from __future__ import annotations

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant

from .common import (
    FakeWeather,
    advance,
    advance_until_dry,
    set_room,
    setup_hub,
    zone,
    zone_data,
)


async def test_rain_does_not_skew_calibration(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """Dry exactly when predicted, after rain: the model was right, so keep it."""
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    coordinator = entry.runtime_data
    await coordinator.async_start_drying("Terrace")
    await advance(hass, freezer, entry, 120)
    weather.set_state("rainy")
    await advance(hass, freezer, entry, 180)
    weather.set_state("cloudy")
    await advance_until_dry(hass, freezer, entry, "Terrace")

    result = await coordinator.async_finish_drying("Terrace", feedback="just_right")

    assert result["calibration"]["applied"]
    assert result["calibration"]["new_factor"] == pytest.approx(1.0, abs=0.02)


async def test_load_dried_mostly_elsewhere_does_not_calibrate(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    coordinator = entry.runtime_data
    await coordinator.async_start_drying("Terrace")
    while zone_data(entry, "Terrace").progress_pct < 85:
        await advance(hass, freezer, entry, 10)
    await coordinator.async_move_drying("Laundry", from_zone="Terrace")

    # The origin of the drying has to survive a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await advance(hass, freezer, entry, 10)
    result = await entry.runtime_data.async_finish_drying("Laundry", feedback="just_right")

    assert result["calibration"]["applied"] is False
    assert result["calibration"]["reason"] == "dried_in_several_zones"
    assert zone_data(entry, "Laundry").auto_calibration_factor == 1.0


async def test_load_moved_early_still_calibrates(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    coordinator = entry.runtime_data
    await coordinator.async_start_drying("Terrace")
    await advance(hass, freezer, entry, 30)
    await coordinator.async_move_drying("Laundry", from_zone="Terrace")
    await advance_until_dry(hass, freezer, entry, "Laundry")

    result = await coordinator.async_finish_drying("Laundry", feedback="just_right")

    assert result["calibration"]["applied"]
    assert result["calibration"]["new_factor"] == pytest.approx(1.0, abs=0.02)
