"""The humidity of a room tells when the laundry in it is dry."""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.airdry.const import DOMAIN

from .common import (
    FakeWeather,
    advance_until_dry,
    set_room,
    setup_hub,
    zone,
    zone_data,
    zone_id,
)

SEEMS_DRY = "binary_sensor.laundry_laundry_seems_dry"
DRY_AFTER = 30.0


class WetRoom:
    """A room that is more humid while the laundry in it is wet."""

    def __init__(self, hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
        self.hass = hass
        self.freezer = freezer
        self.start = dt_util.utcnow()

    async def dry_until(self, entry: MockConfigEntry, hours: float) -> None:
        """Move time forward to some hours after the start."""
        while (elapsed := (dt_util.utcnow() - self.start) / timedelta(hours=1)) < hours:
            drying = 1 / (1 + math.exp((elapsed - DRY_AFTER * 0.85) / 1.5))
            set_room(self.hass, humidity=50 + 20 * (1 - math.exp(-elapsed / 2)) * drying)
            self.freezer.tick(timedelta(minutes=10))
            await entry.runtime_data.async_refresh()
            await self.hass.async_block_till_done()


async def _history(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.services.async_call(
        DOMAIN, "get_history", {}, blocking=True, return_response=True
    )
    return result["loads"][0]


async def test_laundry_that_gets_dry_later_than_estimated(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(
        hass,
        zone("Laundry", "indoor", **set_room(hass, humidity=50.0)),
        zone("Terrace", "outdoor"),
    )
    assert hass.states.get("binary_sensor.terrace_laundry_seems_dry") is None
    assert hass.states.get(SEEMS_DRY).state == "unavailable"
    events = async_capture_events(hass, "airdry_seems_dry")
    session = (await entry.runtime_data.async_start_drying("Laundry", label="Shirts"))["session"]
    assert hass.states.get(SEEMS_DRY).state == "unknown"

    room = WetRoom(hass, freezer)
    await room.dry_until(entry, DRY_AFTER - 8)
    state = hass.states.get(SEEMS_DRY)
    assert state.state == "off"
    assert state.attributes["added_humidity_gm3"] == pytest.approx(3.4, abs=0.3)
    assert state.attributes["highest_added_humidity_gm3"] == pytest.approx(3.4, abs=0.2)
    estimated = zone_data(entry, "Laundry").sessions[0]
    assert estimated.progress_pct == 100.0

    # A restart doesn't lose track of it
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await room.dry_until(entry, DRY_AFTER + 6)
    assert hass.states.get(SEEMS_DRY).state == "on"
    (event,) = events
    assert event.data == {
        "entry_id": entry.entry_id,
        "session_id": session["session_id"],
        "label": "Shirts",
        "zone_id": zone_id(entry, "Laundry"),
        "zone_name": "Laundry",
        "load_type": "normal",
    }

    # It's only a hint, so the load stays open, and nothing is learned from it
    assert zone_data(entry, "Laundry").active_loads_count == 1
    assert zone_data(entry, "Laundry").auto_calibration_factor == 1.0
    await entry.runtime_data.async_finish_drying("Laundry")
    load = await _history(hass)
    assert DRY_AFTER - 1 <= load["seemed_dry_after_hours"] <= DRY_AFTER + 5
    assert load["estimated_dry_after_hours"] < DRY_AFTER - 8
    assert hass.states.get(SEEMS_DRY).state == "unavailable"

    # The next load starts from the beginning
    await entry.runtime_data.async_start_drying("Laundry")
    assert hass.states.get(SEEMS_DRY).state == "unknown"


async def test_laundry_that_only_seemed_dry(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass, humidity=50.0)))
    await entry.runtime_data.async_start_drying("Laundry")
    room = WetRoom(hass, freezer)
    await room.dry_until(entry, DRY_AFTER + 6)
    assert hass.states.get(SEEMS_DRY).state == "on"

    await entry.runtime_data.async_keep_drying("Laundry")
    assert hass.states.get(SEEMS_DRY).state == "unknown"
    await room.dry_until(entry, DRY_AFTER + 12)
    assert hass.states.get(SEEMS_DRY).state == "unknown"
    await entry.runtime_data.async_finish_drying("Laundry")
    load = await _history(hass)
    assert load["seemed_dry_after_hours"] < load["found_damp_hours"] < load["elapsed_hours"]


@pytest.mark.parametrize(
    ("config", "entity_id", "state", "tells"),
    [
        ("dehumidifier_entity", "humidifier.laundry", "on", False),
        ("ac_entity", "climate.laundry", "dry", False),
        ("ac_entity", "climate.laundry", "heat", True),
        ("window_sensors", "binary_sensor.window", "on", False),
        ("fan_entities", "fan.laundry", "on", True),
    ],
)
async def test_rooms_where_something_else_removes_water(
    hass: HomeAssistant,
    weather: FakeWeather,
    freezer: FrozenDateTimeFactory,
    config: str,
    entity_id: str,
    state: str,
    tells: bool,
) -> None:
    hass.states.async_set(entity_id, state)
    value = [entity_id] if config.endswith(("sensors", "entities")) else entity_id
    room = set_room(hass, humidity=50.0)
    entry = await setup_hub(hass, zone("Laundry", "indoor", **room, **{config: value}))
    await entry.runtime_data.async_start_drying("Laundry")
    await WetRoom(hass, freezer).dry_until(entry, 8)
    assert hass.states.get(SEEMS_DRY).state == ("off" if tells else "unknown")


async def test_room_that_does_not_get_humid(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass)))
    await entry.runtime_data.async_start_drying("Laundry")
    await advance_until_dry(hass, freezer, entry, "Laundry")
    assert hass.states.get(SEEMS_DRY).state == "unknown"


async def test_load_moved_into_a_room(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """What the old room told about a load is no longer true in the new one."""
    entry = await setup_hub(
        hass,
        zone("Laundry", "indoor", **set_room(hass, humidity=50.0)),
        zone("Attic", "indoor", **set_room(hass, "attic")),
    )
    await entry.runtime_data.async_start_drying("Laundry")
    await WetRoom(hass, freezer).dry_until(entry, DRY_AFTER + 6)
    assert zone_data(entry, "Laundry").humidity_watch.seems_dry is True
    await entry.runtime_data.async_move_drying("Attic", from_zone="Laundry")
    assert zone_data(entry, "Laundry").humidity_watch is None
    assert hass.states.get("binary_sensor.attic_laundry_seems_dry").state == "unknown"
    await entry.runtime_data.async_finish_drying("Attic")
    assert (await _history(hass))["seemed_dry_after_hours"] is None
