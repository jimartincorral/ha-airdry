"""Create and reconfigure an AirDry hub through the config flow."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.airdry.const import DOMAIN

from .common import WEATHER, FakeWeather, setup_hub, zone, zone_data


async def test_create_hub(hass: HomeAssistant, weather: FakeWeather) -> None:
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert form["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"name": "Home", "weather_entity": WEATHER}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home"
    assert result["result"].state is ConfigEntryState.LOADED


async def test_reconfigure_hub_keeps_zones_and_loads(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), fallback_weather_entity="weather.backup"
    )
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=40)
    replacement = FakeWeather(hass, "weather.replacement")
    replacement.temperature = 27.0
    replacement.register()

    form = await entry.start_reconfigure_flow(hass)
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == "reconfigure"
    suggested = {
        str(field): (field.description or {}).get("suggested_value")
        for field in form["data_schema"].schema
    }
    assert suggested["weather_entity"] == WEATHER
    assert suggested["fallback_weather_entity"] == "weather.backup"
    assert "name" not in suggested

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"weather_entity": "weather.replacement"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # The cleared optional entity is gone, and the new weather is in use
    assert entry.data == {"name": "AirDry", "weather_entity": "weather.replacement"}
    assert entry.state is ConfigEntryState.LOADED
    terrace = zone_data(entry, "Terrace")
    assert terrace.psychrometrics.temp_c == 27.0
    assert terrace.sessions[0].progress_pct == 40
