"""Set up, use, and unload AirDry in Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.airdry.const import DOMAIN

from .common import FakeWeather, set_room, setup_hub, zone, zone_data


async def test_setup_use_and_unload(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.terrace_status").state == "idle"
    assert hass.states.get("sensor.laundry_status").state == "idle"

    result = await hass.services.async_call(
        DOMAIN, "start_drying", {"zone": "Terrace"}, blocking=True, return_response=True
    )
    assert result["session"]["zone_name"] == "Terrace"
    assert zone_data(entry, "Terrace").session_active
    assert hass.states.get("sensor.terrace_status").state == "drying"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_load_survives_reload(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=40)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert zone_data(entry, "Terrace").sessions[0].progress_pct == 40
