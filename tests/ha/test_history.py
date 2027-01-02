"""Finished loads are remembered with their estimated and actual drying times."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.airdry.const import DOMAIN, MAX_HISTORY_LOADS
from custom_components.airdry.diagnostics import async_get_config_entry_diagnostics

from .common import (
    FakeWeather,
    advance,
    advance_until_dry,
    set_room,
    setup_hub,
    zone,
    zone_data,
    zone_id,
)

ACCURACY = "sensor.terrace_estimate_accuracy"


async def _history(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "get_history", data, blocking=True, return_response=True
    )


async def test_load_that_was_damp_when_expected_dry(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    coordinator = entry.runtime_data
    finished = async_capture_events(hass, "airdry_session_finished")
    start = dt_util.utcnow()
    session = (
        await coordinator.async_start_drying(
            "Terrace", load_type="heavy", label="Towels", load_size="large", spin_speed=1000
        )
    )["session"]
    assert hass.states.get(ACCURACY).state == "unknown"
    await advance_until_dry(hass, freezer, entry, "Terrace")
    dry_after = (dt_util.utcnow() - start) / timedelta(hours=1)
    await advance(hass, freezer, entry, 30)

    # What is known so far survives a restart
    await coordinator.async_keep_drying("Terrace")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await advance(hass, freezer, entry, 180)
    elapsed = (dt_util.utcnow() - start) / timedelta(hours=1)
    await entry.runtime_data.async_finish_drying("Terrace", feedback="just_right")
    await hass.async_block_till_done()

    (load,) = (await _history(hass))["loads"]
    estimated = session["time_remaining_hours"]
    damp_after = dry_after + 0.5
    error = estimated - 1.15 * damp_after
    assert load == {
        "entry_id": entry.entry_id,
        "session_id": session["session_id"],
        "label": "Towels",
        "zone_id": zone_id(entry, "Terrace"),
        "zone_name": "Terrace",
        "load_type": "heavy",
        "load_size": "large",
        "spin_speed": 1000,
        "started_at": start.isoformat(),
        "finished_at": dt_util.utcnow().isoformat(),
        "estimated_hours": estimated,
        "temperature_c": 20.0,
        "humidity_pct": 50.0,
        "calibration_factor": 1.0,
        "estimated_dry_after_hours": pytest.approx(dry_after, abs=0.01),
        "found_damp_hours": pytest.approx(damp_after, abs=0.01),
        "seemed_dry_after_hours": None,
        "elapsed_hours": pytest.approx(elapsed, abs=0.01),
        "final_progress_pct": 100.0,
        "feedback": "just_right",
        "moved": False,
        "replaced": False,
        "estimate_error_hours": pytest.approx(error, abs=0.1),
    }
    assert finished[0].data["estimated_hours"] == estimated

    accuracy = hass.states.get(ACCURACY)
    assert float(accuracy.state) == pytest.approx(100 * estimated / (estimated - error), abs=2)
    assert accuracy.attributes["loads"] == accuracy.attributes["too_short"] == 1
    assert accuracy.attributes["too_long"] == 0
    assert accuracy.attributes["average_error_hours"] == load["estimate_error_hours"]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["history"]["loads"] == [load]


async def test_first_estimate_starts_over(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """A correction or a move changes what the load should take."""
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    coordinator = entry.runtime_data

    async def _finish(name: str) -> dict[str, Any]:
        await coordinator.async_finish_drying(name, feedback="already_dry")
        return (await _history(hass))["loads"][0]

    await coordinator.async_start_drying("Terrace", load_type="heavy")
    await advance(hass, freezer, entry, 60)
    await coordinator.async_update_load("Terrace", load_type="light")
    expected = 1 + zone_data(entry, "Terrace").time_remaining_hours
    load = await _finish("Terrace")
    assert load["estimated_hours"] == pytest.approx(expected, abs=0.1)
    assert load["estimate_error_hours"] == pytest.approx(expected - 1, abs=0.1)

    await coordinator.async_start_drying("Terrace")
    await advance(hass, freezer, entry, 60)
    # A new label changes nothing
    before = zone_data(entry, "Terrace").estimate_normal_hours
    await coordinator.async_update_load("Terrace", label="Shirts")
    await coordinator.async_move_drying("Laundry", from_zone="Terrace")
    expected = 1 + zone_data(entry, "Laundry").time_remaining_hours
    assert expected > before + 1
    load = await _finish("Laundry")
    assert load["label"] == "Shirts"
    assert load["moved"] is True
    assert load["estimated_hours"] == pytest.approx(expected, abs=0.1)
    # It says nothing about either zone
    assert load["estimate_error_hours"] is None
    assert zone_data(entry, "Laundry").accuracy is None


async def test_estimate_waits_for_readings(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass)))
    hass.states.async_set("sensor.room_temperature", "unavailable")
    freezer.tick(timedelta(hours=1))
    await entry.runtime_data.async_start_drying("Laundry")
    await entry.runtime_data.async_finish_drying("Laundry")
    assert (await _history(hass))["loads"][0]["estimated_hours"] is None

    await entry.runtime_data.async_start_drying("Laundry")
    freezer.tick(timedelta(hours=1))
    set_room(hass)
    await entry.runtime_data.async_refresh()
    expected = 1 + zone_data(entry, "Laundry").time_remaining_hours
    await entry.runtime_data.async_finish_drying("Laundry")
    load = (await _history(hass))["loads"][0]
    # The hour without readings counts once they are back
    assert load["estimated_hours"] == pytest.approx(expected, abs=0.1)


async def test_loads_from_older_versions(
    hass: HomeAssistant, weather: FakeWeather, hass_storage: dict[str, Any]
) -> None:
    """Their first estimate is unknown, and they were neither big nor spun slowly."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="AirDry",
        data={"name": "AirDry", "weather_entity": "weather.home"},
        options={"default_spin_speed": 800},
        subentries_data=[zone("Terrace", "outdoor")],
    )
    started = dt_util.utcnow() - timedelta(hours=3)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "data": {
            "sessions": {
                zone_id(entry, "Terrace"): [
                    {
                        "session_id": "old",
                        "started_at": started.isoformat(),
                        "load_type": "normal",
                        "progress_pct": 40.0,
                        "last_tick_at": dt_util.utcnow().isoformat(),
                    }
                ]
            }
        },
    }
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    (session,) = zone_data(entry, "Terrace").sessions
    assert (session.load_size, session.spin_speed) == ("medium", 1200)
    assert session.progress_pct == 40.0

    await entry.runtime_data.async_finish_drying("Terrace", feedback="already_dry")
    (load,) = (await _history(hass))["loads"]
    assert load["estimated_hours"] is load["estimate_error_hours"] is None


async def test_history_of_zones_and_hubs(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    home = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Balcony", "outdoor"))
    cabin = await setup_hub(hass, zone("Porch", "outdoor_covered"))

    async def _dry(entry: MockConfigEntry, name: str, **values: Any) -> None:
        freezer.tick(timedelta(minutes=1))
        await entry.runtime_data.async_start_drying(name, **values)

    await _dry(home, "Terrace", label="first")
    await _dry(home, "Terrace", label="second", replace_existing=True)
    await home.runtime_data.async_finish_drying("Terrace")
    await _dry(cabin, "Porch", label="third")
    await cabin.runtime_data.async_finish_drying("Porch")
    await _dry(home, "Balcony", label="fourth")
    await home.runtime_data.async_finish_drying("Balcony")

    history = await _history(hass)
    loads = [(load["label"], load["zone_name"], load["replaced"]) for load in history["loads"]]
    assert loads == [
        ("fourth", "Balcony", False),
        ("third", "Porch", False),
        ("second", "Terrace", False),
        ("first", "Terrace", True),
    ]
    assert {z["zone_name"]: z["entry_id"] for z in history["zones"]} == {
        "Terrace": home.entry_id,
        "Balcony": home.entry_id,
        "Porch": cabin.entry_id,
    }

    def _labels(history: dict[str, Any]) -> list[str]:
        return [load["label"] for load in history["loads"]]

    assert _labels(await _history(hass, entry_id=cabin.entry_id)) == ["third"]
    of_zone = await _history(hass, zone="Terrace")
    assert _labels(of_zone) == ["second", "first"]
    assert [z["zone_name"] for z in of_zone["zones"]] == ["Terrace"]


async def test_history_has_a_limit(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    history = entry.runtime_data.history
    template = {"zone_id": "gone", "finished_at": datetime.min.isoformat()}
    await history.async_add([{**template, "label": str(n)} for n in range(MAX_HISTORY_LOADS)])
    await entry.runtime_data.async_start_drying("Terrace", label="newest")
    await entry.runtime_data.async_finish_drying("Terrace")
    assert len(history.loads) == MAX_HISTORY_LOADS
    assert history.loads[0]["label"] == "newest"
    assert history.loads[-1]["label"] == str(MAX_HISTORY_LOADS - 2)
