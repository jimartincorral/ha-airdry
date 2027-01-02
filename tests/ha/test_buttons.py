"""The buttons of a zone teach AirDry how long laundry takes there."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_capture_events

from .common import FakeWeather, advance, advance_until_dry, setup_hub, zone, zone_data

MARK_DRY = "button.terrace_mark_dry"
STILL_DAMP = "button.terrace_still_damp"


async def _press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    await hass.async_block_till_done()


async def test_still_damp_then_dry(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    finished = async_capture_events(hass, "airdry_session_finished")
    assert hass.states.get(STILL_DAMP).state == "unavailable"
    await entry.runtime_data.async_start_drying("Terrace")
    assert hass.states.get(STILL_DAMP).state != "unavailable"
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await advance(hass, freezer, entry, 60)

    await _press(hass, STILL_DAMP)
    terrace = zone_data(entry, "Terrace")
    assert terrace.status == "drying"
    assert terrace.active_loads_count == 1
    slower = terrace.auto_calibration_factor
    assert slower < 1.0

    await advance_until_dry(hass, freezer, entry, "Terrace")
    await _press(hass, MARK_DRY)
    terrace = zone_data(entry, "Terrace")
    assert terrace.active_loads_count == 0
    assert terrace.auto_calibration_factor < slower
    assert finished[0].data["feedback"] == "just_right"
    accuracy = hass.states.get("sensor.terrace_estimate_accuracy")
    assert float(accuracy.state) < 100
    assert accuracy.attributes["too_short"] == 1


async def test_dry_before_or_after_the_estimate(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await advance(hass, freezer, entry, 5 * 60)
    await _press(hass, MARK_DRY)
    # It was dry for hours already
    assert zone_data(entry, "Terrace").auto_calibration_factor == 1.0
    assert hass.states.get("sensor.terrace_estimate_accuracy").state == "100"

    await entry.runtime_data.async_start_drying("Terrace")
    while zone_data(entry, "Terrace").progress_pct < 70:
        await advance(hass, freezer, entry, 10)
    await _press(hass, MARK_DRY)
    assert zone_data(entry, "Terrace").auto_calibration_factor > 1.0


async def test_load_started_by_mistake(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")
    await advance(hass, freezer, entry, 20)
    await _press(hass, MARK_DRY)
    assert zone_data(entry, "Terrace").active_loads_count == 0
    assert zone_data(entry, "Terrace").auto_calibration_factor == 1.0
    assert hass.states.get("sensor.terrace_estimate_accuracy").state == "unknown"
