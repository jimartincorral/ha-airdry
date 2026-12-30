"""Set up, use, and unload AirDry in Home Assistant."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airdry.const import DOMAIN
from custom_components.airdry.coordinator import AirDryCoordinator

from .common import WEATHER, FakeWeather, set_room, setup_hub, zone, zone_data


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


async def test_deleting_the_hub_deletes_its_data(
    hass: HomeAssistant, weather: FakeWeather, hass_storage: dict[str, Any]
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await entry.runtime_data.async_start_drying("Terrace")
    await entry.runtime_data.async_finish_drying("Terrace")
    keys = {f"{DOMAIN}.{entry.entry_id}", f"{DOMAIN}.{entry.entry_id}.history"}
    assert keys <= hass_storage.keys()

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert not keys & hass_storage.keys()


async def test_failed_setup_stops_listening(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="AirDry",
        data={"name": "AirDry", "weather_entity": WEATHER},
        subentries_data=[zone("Terrace", "outdoor")],
    )
    entry.add_to_hass(hass)
    with (
        patch.object(AirDryCoordinator, "_async_update_data", side_effect=UpdateFailed),
        patch.object(AirDryCoordinator, "_handle_state_event") as handle_state_event,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        weather.set_state("sunny")
        await hass.async_block_till_done()
    handle_state_event.assert_not_called()
