"""Create and reconfigure an AirDry hub through the config flow."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airdry.const import DOMAIN

from .common import WEATHER, FakeWeather, set_room, setup_hub, zone, zone_data, zone_id

STRINGS = Path(__file__).parents[2] / "custom_components" / DOMAIN / "strings.json"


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


async def _add_zone(hass: HomeAssistant, entry: MockConfigEntry, name: str) -> dict[str, Any]:
    """Submit the first step of the zone flow, and the second one if it's offered."""
    flow = hass.config_entries.subentries
    form = await flow.async_init((entry.entry_id, "zone"), context={"source": SOURCE_USER})
    result = await flow.async_configure(
        form["flow_id"], {"name": name, "zone_type": "outdoor"}
    )
    if result["step_id"] == "outdoor":
        result = await flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    return result


async def _reconfigure_zone(
    hass: HomeAssistant, entry: MockConfigEntry, zone_name: str, **data: Any
) -> dict[str, Any]:
    subentry = entry.subentries[zone_id(entry, zone_name)]
    current = {k: v for k, v in subentry.data.items() if k != "zone_type"}
    form = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "zone"),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
    )
    result = await hass.config_entries.subentries.async_configure(
        form["flow_id"], {"name": zone_name, **current, **data}
    )
    await hass.async_block_till_done()
    return result


async def test_zone_names_are_unique(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(hass)
    assert (await _add_zone(hass, entry, "Terrace"))["type"] is FlowResultType.CREATE_ENTRY

    result = await _add_zone(hass, entry, " terrace ")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"name": "name_in_use"}
    # Correcting the name continues the same form
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Balcony", "zone_type": "outdoor"}
    )
    assert result["step_id"] == "outdoor"
    await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    result = await _reconfigure_zone(hass, entry, "Balcony", name="TERRACE")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"name": "name_in_use"}
    assert {s.title for s in entry.subentries.values()} == {"Terrace", "Balcony"}


async def test_renaming_a_zone_frees_its_name(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    # common.zone() sets a unique ID made from the name, like AirDry up to 1.4.0
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    result = await _reconfigure_zone(hass, entry, "Terrace", name="Balcony")
    assert result["reason"] == "reconfigure_successful"

    assert (await _add_zone(hass, entry, "Terrace"))["type"] is FlowResultType.CREATE_ENTRY
    assert {s.title for s in entry.subentries.values()} == {"Terrace", "Balcony"}


async def test_changing_the_area_moves_the_device(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    areas = ar.async_get(hass)
    garden, kitchen, attic = (areas.async_create(n).id for n in ("Garden", "Kitchen", "Attic"))
    entry = await setup_hub(hass, zone("Terrace", "outdoor", area_id=garden))
    devices = dr.async_get(hass)
    identifier = (DOMAIN, f"{entry.entry_id}_{zone_id(entry, 'Terrace')}")

    def _device() -> dr.DeviceEntry:
        return next(
            device
            for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
            if identifier in device.identifiers
        )

    assert _device().area_id == garden
    await _reconfigure_zone(hass, entry, "Terrace", area_id=kitchen)
    assert _device().area_id == kitchen

    # Other changes leave an area alone that was chosen on the device page
    devices.async_update_device(_device().id, area_id=attic)
    await _reconfigure_zone(hass, entry, "Terrace", sun_exposure="shade")
    assert _device().area_id == attic


async def test_disabling_manual_boost_removes_the_switch(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    entry = await setup_hub(
        hass, zone("Laundry", "indoor", **set_room(hass), has_manual_boost=True)
    )
    switch = "switch.laundry_manual_ac_fan_boost"
    assert hass.states.get(switch).state == "off"
    await entry.runtime_data.async_set_manual_boost("Laundry", True)

    await _reconfigure_zone(hass, entry, "Laundry", has_manual_boost=False)
    assert hass.states.get(switch) is None
    assert er.async_get(hass).async_get(switch) is None

    # Turning the option on again starts with the boost off
    await _reconfigure_zone(hass, entry, "Laundry", has_manual_boost=True)
    assert hass.states.get(switch).state == "off"


async def test_options(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    before = zone_data(entry, "Terrace").estimate_normal_hours

    form = await hass.config_entries.options.async_init(entry.entry_id)
    texts = json.loads(STRINGS.read_text(encoding="utf-8"))["options"]["step"]["init"]
    assert {str(field) for field in form["data_schema"].schema} == set(texts["data"])
    values = {
        str(field): field.description["suggested_value"] for field in form["data_schema"].schema
    }
    assert values["default_spin_speed"] == 1200
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {**values, "default_spin_speed": 800}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Estimates are about a new load, and that is spun slower now
    assert zone_data(entry, "Terrace").estimate_normal_hours > before * 1.2
    await entry.runtime_data.async_start_drying("Terrace")
    (load,) = zone_data(entry, "Terrace").sessions
    assert load.spin_speed == 800
    assert load.time_remaining_hours == zone_data(entry, "Terrace").estimate_normal_hours
