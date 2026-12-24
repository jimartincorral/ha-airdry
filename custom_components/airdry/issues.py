"""Repair notices for settings that keep AirDry from working well."""

from __future__ import annotations

from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import CONF_FALLBACK_WEATHER_ENTITY, CONF_WEATHER_ENTITY, DOMAIN

ISSUE_NO_HOURLY_FORECAST = "no_hourly_forecast"


@callback
def async_check_weather(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Tell the user if none of the hub's weather providers has hourly forecasts."""
    issue_id = f"{ISSUE_NO_HOURLY_FORECAST}_{entry.entry_id}"
    entity_ids = [
        entity_id
        for key in (CONF_WEATHER_ENTITY, CONF_FALLBACK_WEATHER_ENTITY)
        if (entity_id := entry.data.get(key))
    ]
    states = [hass.states.get(entity_id) for entity_id in entity_ids]
    if any(
        state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) & WeatherEntityFeature.FORECAST_HOURLY
        for state in states
        if state is not None
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    if None in states:
        return  # Can't tell yet, for example while Home Assistant starts
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_NO_HOURLY_FORECAST,
        translation_placeholders={"hub": entry.title, "entities": ", ".join(entity_ids)},
    )


@callback
def async_clear_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove all of a hub's notices."""
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and entry.entry_id in issue_id:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
