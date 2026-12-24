"""Repair notices for settings that keep AirDry from working well."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .common import WEATHER, FakeWeather, advance, setup_hub, zone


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
