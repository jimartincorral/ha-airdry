"""Loads keep the right progress and settings, whatever happens around them."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
import voluptuous as vol
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.airdry.const import DOMAIN

from .common import (
    WEATHER,
    FakeWeather,
    advance,
    advance_until_dry,
    set_room,
    setup_hub,
    zone,
    zone_data,
    zone_id,
)


async def _terrace_and_laundry(hass: HomeAssistant) -> MockConfigEntry:
    return await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )


async def test_moving_counts_drying_since_the_last_update(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _terrace_and_laundry(hass)
    await entry.runtime_data.async_start_drying("Terrace")
    rate = zone_data(entry, "Terrace").rate_pct_h

    freezer.tick(timedelta(minutes=9))
    await entry.runtime_data.async_move_drying("Laundry", from_zone="Terrace")

    load = zone_data(entry, "Laundry").sessions[0]
    assert load.delivered_units == pytest.approx(rate * 9 / 60, abs=0.1)


async def test_finishing_counts_drying_since_the_last_update(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _terrace_and_laundry(hass)
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=99.9)
    dry_events = async_capture_events(hass, "airdry_estimated_dry")

    freezer.tick(timedelta(minutes=9))
    result = await entry.runtime_data.async_finish_drying("Terrace")
    await hass.async_block_till_done()

    assert result["final_progress_pct"] == 100
    # Whoever just collected the load doesn't need to hear that it is dry
    assert not dry_events


async def test_overlapping_updates_count_time_once(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _terrace_and_laundry(hass)
    coordinator = entry.runtime_data
    await coordinator.async_start_drying("Terrace")
    rate = zone_data(entry, "Terrace").rate_pct_h

    # The first update waits for a slow weather service while a second one runs
    answer = asyncio.Event()
    slow_calls = [answer.wait]

    async def _slow_forecast(call: ServiceCall) -> dict[str, Any]:
        if slow_calls:
            await slow_calls.pop()()
        return await weather.async_handle_forecast(call)

    hass.services.async_register(
        "weather", "get_forecasts", _slow_forecast, supports_response="only"
    )
    freezer.tick(timedelta(minutes=20))
    first = hass.async_create_task(coordinator.async_refresh())
    for _ in range(5):
        await asyncio.sleep(0)
    freezer.tick(timedelta(minutes=5))
    second = hass.async_create_task(coordinator.async_refresh())
    for _ in range(20):
        await asyncio.sleep(0)
    answer.set()
    await asyncio.gather(first, second)
    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()

    load = zone_data(entry, "Terrace").sessions[0]
    assert load.delivered_units == pytest.approx(rate * 0.5, abs=0.1)


async def _pass_time(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int) -> None:
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_busy_sensor_does_not_block_updates(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _terrace_and_laundry(hass)
    with patch.object(entry.runtime_data, "async_request_refresh") as request_refresh:
        for step in range(60):
            set_room(hass, temperature=20.0 + step / 100)
            await _pass_time(hass, freezer, 4)

    # Four minutes of changes: about one update a minute, not one per change
    assert 3 <= request_refresh.await_count <= 5


async def test_quiet_sensor_updates_quickly(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _terrace_and_laundry(hass)
    for temperature in (24.0, 28.0):
        set_room(hass, temperature=temperature)
        await _pass_time(hass, freezer, 6)
        assert zone_data(entry, "Laundry").psychrometrics.temp_c == temperature
        await _pass_time(hass, freezer, 120)


async def test_load_selector_is_for_the_next_load(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    entry = await _terrace_and_laundry(hass)
    selector = "select.terrace_load_type"

    async def _select(option: str) -> None:
        await hass.services.async_call(
            "select", "select_option", {"entity_id": selector, "option": option}, blocking=True
        )
        assert hass.states.get(selector).state == option

    async def _start() -> None:
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.terrace_start_drying"}, blocking=True
        )

    def _loads() -> list[str]:
        return [load.load_type for load in zone_data(entry, "Terrace").sessions]

    await _select("light")
    await _start()
    await _select("heavy")
    assert _loads() == ["light"]
    await _start()
    assert _loads() == ["light", "heavy"]
    await _select("delicate")
    assert _loads() == ["light", "heavy"]


async def _update_load(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "update_load", data, blocking=True, return_response=True
    )


async def test_correcting_the_load_type(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """A corrected load ends up like one that had the right type from the start."""
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Balcony", "outdoor"))
    coordinator = entry.runtime_data
    await coordinator.async_start_drying("Terrace", load_type="heavy", initial_progress=20)
    await coordinator.async_start_drying("Balcony", load_type="light", initial_progress=20)
    await advance(hass, freezer, entry, 60)
    freezer.tick(timedelta(minutes=5))

    result = await _update_load(hass, zone="Balcony", load_type="heavy")

    right, corrected = (zone_data(entry, n).sessions[0] for n in ("Terrace", "Balcony"))
    assert result["session"]["load_type"] == corrected.load_type == "heavy"
    assert corrected.progress_pct == pytest.approx(right.progress_pct, abs=0.1)
    assert corrected.delivered_units == pytest.approx(right.delivered_units, abs=0.1)
    assert corrected.time_remaining_hours == right.time_remaining_hours
    # The selection for the next load stays
    assert hass.states.get("select.balcony_load_type").state == "light"


async def test_size_and_spin_speed(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    started = async_capture_events(hass, "airdry_session_started")

    async def _hours(name: str, **data: Any) -> float:
        result = await hass.services.async_call(
            DOMAIN,
            "start_drying",
            {"zone": name, "replace_existing": True, **data},
            blocking=True,
            return_response=True,
        )
        return result["session"]["time_remaining_hours"]

    normal = await _hours("Terrace")
    assert started[-1].data["load_size"] == "medium"
    assert started[-1].data["spin_speed"] == 1200
    assert await _hours("Terrace", spin_speed=800) > normal * 1.2
    # Only a room gets humid from the size of a load
    assert await _hours("Terrace", load_size="large") == normal
    assert await _hours("Laundry", load_size="large") > await _hours("Laundry", load_size="small")

    # Like the type, the size is selected for the next load, and a load can be corrected
    selector = "select.laundry_load_size"
    assert hass.states.get(selector).state == "small"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": selector, "option": "large"}, blocking=True
    )
    (load,) = zone_data(entry, "Laundry").sessions
    assert load.load_size == "small"
    result = await _update_load(hass, zone="Laundry", load_size="medium", spin_speed=1600)
    assert result["session"]["load_size"] == "medium"
    assert result["session"]["spin_speed"] == 1600
    assert await hass.config_entries.async_reload(entry.entry_id)
    (load,) = zone_data(entry, "Laundry").sessions
    assert (load.load_size, load.spin_speed) == ("medium", 1600)
    assert hass.states.get(selector).state == "large"

    with pytest.raises(vol.Invalid):
        await _update_load(hass, zone="Laundry", spin_speed=5000)


async def test_corrected_load_is_announced_again(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _terrace_and_laundry(hass)
    dry_events = async_capture_events(hass, "airdry_estimated_dry")
    await entry.runtime_data.async_start_drying("Terrace", load_type="light")
    await advance_until_dry(hass, freezer, entry, "Terrace")
    assert len(dry_events) == 1

    await _update_load(hass, zone="Terrace", load_type="heavy")
    assert zone_data(entry, "Terrace").status == "drying"
    # What it was started with survives a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await hass.async_block_till_done()
    assert len(dry_events) == 2


async def test_choosing_the_load_to_update(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await _terrace_and_laundry(hass)
    coordinator = entry.runtime_data
    with pytest.raises(ServiceValidationError, match="No active drying session"):
        await _update_load(hass, zone="Terrace", load_type="light")

    first = await coordinator.async_start_drying("Terrace", label="Towels")
    result = await _update_load(hass, zone="Terrace", label="Sheets")
    assert result["session"]["label"] == "Sheets"
    assert result["session"]["load_type"] == "normal"

    await coordinator.async_start_drying("Terrace")
    with pytest.raises(ServiceValidationError, match="session_id is required"):
        await _update_load(hass, zone="Terrace", label="Shirts")
    result = await _update_load(
        hass, session_id=first["session"]["session_id"], load_type="delicate", label=""
    )
    assert result["session"]["label"] is None
    assert [s.load_type for s in zone_data(entry, "Terrace").sessions] == ["delicate", "normal"]

    with pytest.raises(vol.Invalid):
        await _update_load(hass, zone="Terrace")


async def test_moving_a_load_keeps_the_selection(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    entry = await _terrace_and_laundry(hass)
    await entry.runtime_data.async_set_load_type("Laundry", "delicate")
    await entry.runtime_data.async_start_drying("Terrace", load_type="heavy")
    await entry.runtime_data.async_move_drying("Laundry", from_zone="Terrace")

    assert zone_data(entry, "Laundry").sessions[0].load_type == "heavy"
    assert hass.states.get("select.laundry_load_type").state == "delicate"


async def test_replaced_loads_are_reported_as_finished(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    entry = await _terrace_and_laundry(hass)
    coordinator = entry.runtime_data
    old = [
        (await coordinator.async_start_drying("Terrace", label=label))["session"]["session_id"]
        for label in ("Towels", "Shirts")
    ]
    finished = async_capture_events(hass, "airdry_session_finished")

    await coordinator.async_start_drying("Terrace", replace_existing=True)
    await hass.async_block_till_done()

    assert [event.data["session_id"] for event in finished] == old
    assert [event.data["replaced"] for event in finished] == [True, True]
    assert all(event.data["calibration"]["applied"] is False for event in finished)
    assert len(zone_data(entry, "Terrace").sessions) == 1

    await coordinator.async_finish_drying("Terrace")
    await hass.async_block_till_done()
    assert finished[-1].data["replaced"] is False


async def test_evaluate_covers_every_hub(hass: HomeAssistant, weather: FakeWeather) -> None:
    home = await setup_hub(hass, zone("Terrace", "outdoor"))

    async def _evaluate(**data: Any) -> dict[str, Any]:
        return await hass.services.async_call(
            DOMAIN, "evaluate", data, blocking=True, return_response=True
        )

    single = await _evaluate()
    assert single["entry_id"] == home.entry_id

    damp = set_room(hass, "cabin", temperature=12.0, humidity=80.0)
    cabin = await setup_hub(hass, zone("Cabin", "indoor", **damp), weather_entity=WEATHER)
    await cabin.runtime_data.async_start_drying("Cabin")

    result = await _evaluate()
    assert {z["name"]: z["entry_id"] for z in result["zones"]} == {
        "Terrace": home.entry_id,
        "Cabin": cabin.entry_id,
    }
    assert [s["zone_name"] for s in result["sessions"]] == ["Cabin"]
    assert result["active_sessions_count"] == 1
    assert result["best_zone_id"] == zone_id(home, "Terrace")
    assert result["best_zone_name"] == "Terrace"

    only_cabin = await _evaluate(entry_id=cabin.entry_id)
    assert [z["name"] for z in only_cabin["zones"]] == ["Cabin"]
