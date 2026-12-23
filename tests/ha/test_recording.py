"""Long details are shown in the sensors but not recorded in the database."""

from __future__ import annotations

import json

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .common import FakeWeather, set_room, setup_hub, zone


def _recorded_size(state: State) -> int:
    """Return the size of the attributes the recorder stores for a state."""
    skipped = state.state_info["unrecorded_attributes"]
    return len(json.dumps({k: v for k, v in state.attributes.items() if k not in skipped}))


async def test_recorded_attributes_stay_small(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(
        hass,
        zone("Terrace", "outdoor"),
        zone("Porch", "outdoor_covered"),
        zone("Laundry", "indoor", **set_room(hass), has_manual_boost=True),
    )
    for _ in range(4):
        await entry.runtime_data.async_start_drying("Terrace")
        await entry.runtime_data.async_start_drying("Laundry")

    assert len(hass.states.get("sensor.airdry_active_sessions").attributes["sessions"]) == 8
    assert len(hass.states.get("sensor.terrace_status").attributes["sessions"]) == 4
    assert len(hass.states.get("sensor.airdry_best_drying_zone").attributes["zones"]) == 3

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    sizes = {
        entity.entity_id: _recorded_size(state)
        for entity in entities
        if (state := hass.states.get(entity.entity_id))
    }
    assert len(sizes) > 20
    assert max(sizes.values()) < 1200, sizes
