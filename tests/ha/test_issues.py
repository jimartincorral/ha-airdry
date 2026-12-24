"""Repair notices for settings that keep AirDry from working well."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .common import WEATHER, FakeWeather, advance, set_room, setup_hub, zone


def _issues(hass: HomeAssistant) -> dict[str, ir.IssueEntry]:
    issues = ir.async_get(hass).issues.values()
    return {i.translation_key: i for i in issues if i.domain == "airdry" and i.translation_key}


async def test_weather_without_hourly_forecast(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    weather.hourly = False
    hass.states.async_remove(WEATHER)
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    assert not _issues(hass)  # The weather may still be starting

    weather.set_state("cloudy")
    await advance(hass, freezer, entry, 10)
    issue = _issues(hass)["no_hourly_forecast"]
    assert issue.translation_placeholders == {"hub": entry.title, "entities": WEATHER}

    # A fallback with hourly forecasts is enough
    FakeWeather(hass, "weather.backup").set_state("cloudy")
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "fallback_weather_entity": "weather.backup"}
    )
    await hass.async_block_till_done()
    assert not _issues(hass)


def _missing(hass: HomeAssistant) -> dict[str, str]:
    """Return the missing entities of all notices, and what uses them."""
    return {
        i.translation_placeholders["entity"]: i.translation_placeholders["used_by"]
        for i in ir.async_get(hass).issues.values()
        if i.translation_key == "missing_entity" and i.translation_placeholders
    }


async def test_missing_entities(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    room = set_room(hass)
    hass.states.async_set("fan.shared", "off")
    entry = await setup_hub(
        hass,
        zone("Laundry", "indoor", **room, fan_entities=["fan.shared"]),
        zone("Attic", "indoor", **set_room(hass, "attic"), fan_entities=["fan.shared"]),
        outdoor_temp_sensor="sensor.balcony",
    )
    # The balcony sensor never existed, but it could still be loading
    await advance(hass, freezer, entry, 4, step=1)
    assert not _missing(hass)
    await advance(hass, freezer, entry, 1, step=1)
    assert _missing(hass) == {"sensor.balcony": "AirDry"}

    # Entities that are back within a few minutes or just unavailable are fine
    hass.states.async_remove("fan.shared")
    await advance(hass, freezer, entry, 4, step=1)
    hass.states.async_set("fan.shared", "off")
    hass.states.async_set(room["temp_sensor"], "unavailable")
    await advance(hass, freezer, entry, 4, step=1)
    hass.states.async_remove("fan.shared")
    await advance(hass, freezer, entry, 4, step=1)
    assert _missing(hass) == {"sensor.balcony": "AirDry"}

    # One notice names every zone that uses the entity
    await advance(hass, freezer, entry, 2, step=1)
    assert _missing(hass) == {"sensor.balcony": "AirDry", "fan.shared": "Laundry, Attic"}

    # Fixed by restoring the entity, or by choosing another one
    hass.states.async_set("fan.shared", "off")
    await advance(hass, freezer, entry, 1, step=1)
    assert _missing(hass) == {"sensor.balcony": "AirDry"}
    data = {k: v for k, v in entry.data.items() if k != "outdoor_temp_sensor"}
    hass.config_entries.async_update_entry(entry, data=data)
    await hass.async_block_till_done()
    assert not _missing(hass)


async def test_disabled_entity(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    registry = er.async_get(hass)
    fan = registry.async_get_or_create("fan", "demo", "1", suggested_object_id="laundry")
    entry = await setup_hub(
        hass, zone("Laundry", "indoor", **set_room(hass), fan_entities=[fan.entity_id])
    )
    # Its integration hasn't added it yet
    await advance(hass, freezer, entry, 20)
    assert not _missing(hass)

    registry.async_update_entity(fan.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await advance(hass, freezer, entry, 20)
    assert _missing(hass) == {fan.entity_id: "Laundry"}


async def test_entities_can_be_missing_while_starting(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    hass.set_state(CoreState.starting)
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), outdoor_temp_sensor="sensor.slow")
    await advance(hass, freezer, entry, 20)
    assert not _missing(hass)

    hass.set_state(CoreState.running)
    await advance(hass, freezer, entry, 20)
    assert _missing(hass) == {"sensor.slow": "AirDry"}

    await hass.config_entries.async_remove(entry.entry_id)
    assert not _missing(hass)


async def test_notices_go_away_with_the_hub(hass: HomeAssistant, weather: FakeWeather) -> None:
    weather.hourly = False
    weather.set_state("cloudy")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    assert _issues(hass)

    # A reload keeps it, or a notice the user ignored would come back
    ir.async_ignore_issue(hass, "airdry", _issues(hass)["no_hourly_forecast"].issue_id, True)
    await hass.config_entries.async_reload(entry.entry_id)
    assert _issues(hass)["no_hourly_forecast"].dismissed_version

    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    assert not _issues(hass)

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    assert _issues(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    assert not _issues(hass)
