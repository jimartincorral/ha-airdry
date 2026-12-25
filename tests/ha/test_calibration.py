"""Auto-calibration only learns from drying that happened in the zone, and only once."""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.airdry.const import DOMAIN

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


async def _keep_drying(hass: HomeAssistant, **data: str) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "keep_drying", data, blocking=True, return_response=True
    )


async def test_damp_load_stays_open(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """A load that isn't dry when expected keeps drying, and is announced again."""
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    dry_events = async_capture_events(hass, "airdry_estimated_dry")
    finished_events = async_capture_events(hass, "airdry_session_finished")
    started = await entry.runtime_data.async_start_drying("Terrace")
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await advance(hass, freezer, entry, 60)

    kept = await _keep_drying(hass, zone="Terrace")

    (load,) = zone_data(entry, "Terrace").sessions
    assert load.session_id == started["session"]["session_id"]
    assert kept["session"] == load.as_dict()
    assert kept["name"] == "Terrace"
    assert zone_data(entry, "Terrace").status == "drying"
    assert load.progress_pct == pytest.approx(93.6, abs=0.1)
    assert load.time_remaining_hours > 0.5

    # What it was set back to survives a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert zone_data(entry, "Terrace").status == "drying"
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await hass.async_block_till_done()
    assert len(dry_events) == 2
    assert finished_events == []


async def test_damp_load_calibrates_once(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")
    await advance_until_dry(hass, freezer, entry, "Terrace")

    first = await _keep_drying(hass, zone="Terrace")
    assert first["calibration"]["applied"]
    slower = first["calibration"]["new_factor"]
    assert 0.9 <= slower < 1.0
    assert first["auto_calibration_factor"] == slower

    # Two people can say it
    second = await _keep_drying(hass, zone="Terrace")
    assert second["calibration"]["reason"] == "consistent_with_model"

    # Then it's dry when expected, so there is nothing more to learn
    await advance_until_dry(hass, freezer, entry, "Terrace")
    result = await entry.runtime_data.async_finish_drying("Terrace", feedback="just_right")
    assert result["calibration"]["new_factor"] == pytest.approx(slower, abs=0.02)


async def test_damp_load_that_should_be_damp(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")
    await advance(hass, freezer, entry, 60)
    before = zone_data(entry, "Terrace").sessions[0]

    kept = await _keep_drying(hass, zone="Terrace")

    assert kept["session"]["progress_pct"] == before.progress_pct
    assert kept["session"]["time_remaining_hours"] == before.time_remaining_hours
    assert kept["calibration"]["applied"] is False


async def test_damp_load_without_calibration(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    hass.config_entries.async_update_entry(entry, options={"auto_calibration": False})
    await hass.async_block_till_done()
    await entry.runtime_data.async_start_drying("Terrace")
    await advance_until_dry(hass, freezer, entry, "Terrace")

    kept = await _keep_drying(hass, zone="Terrace")

    assert zone_data(entry, "Terrace").status == "drying"
    assert kept["calibration"] == {"applied": False, "reason": "disabled"}
    assert kept["auto_calibration_factor"] == 1.0


async def test_choosing_the_damp_load(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    start = entry.runtime_data.async_start_drying
    wet = await start("Terrace", initial_progress=10)
    dry = await start("Terrace", initial_progress=100)

    # The one closest to dry, like when finishing
    kept = await _keep_drying(hass, zone="Terrace")
    assert kept["session"]["session_id"] == dry["session"]["session_id"]
    kept = await _keep_drying(hass, session_id=wet["session"]["session_id"])
    assert kept["session"]["progress_pct"] == pytest.approx(10, abs=0.1)

    with pytest.raises(ServiceValidationError) as error:
        await _keep_drying(hass)
    assert error.value.translation_key == "zone_or_session_required"
