"""Repair notices for settings that keep AirDry from working well."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import CONF_FALLBACK_WEATHER_ENTITY, CONF_WEATHER_ENTITY, DOMAIN

ISSUE_MISSING_ENTITY = "missing_entity"
ISSUE_NO_HOURLY_FORECAST = "no_hourly_forecast"

# Entities can be gone for a moment, for example while templates are reloaded
MISSING_ENTITY_DELAY = timedelta(minutes=5)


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
def async_check_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    used_by: Mapping[str, list[str]],
    missing_since: dict[str, datetime],
    now: datetime,
) -> None:
    """Tell the user about entities that AirDry uses but no longer exist.

    `missing_since` is kept by the caller between checks.
    """
    if hass.state is not CoreState.running:
        return  # Many entities don't exist yet
    missing = {entity_id for entity_id in used_by if _is_missing(hass, entity_id)}
    for entity_id in missing_since.keys() - missing:
        del missing_since[entity_id]

    prefix = f"{ISSUE_MISSING_ENTITY}_{entry.entry_id}_"
    for domain, issue_id in list(ir.async_get(hass).issues):
        if (
            domain == DOMAIN
            and issue_id.startswith(prefix)
            and issue_id.removeprefix(prefix) not in missing
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)

    for entity_id in missing:
        if now - missing_since.setdefault(entity_id, now) < MISSING_ENTITY_DELAY:
            continue
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{prefix}{entity_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_MISSING_ENTITY,
            translation_placeholders={
                "entity": entity_id,
                "used_by": ", ".join(used_by[entity_id]),
            },
        )


def _is_missing(hass: HomeAssistant, entity_id: str) -> bool:
    """Return True if the entity was deleted, renamed, or disabled."""
    if hass.states.get(entity_id) is not None:
        return False
    registered = er.async_get(hass).async_get(entity_id)
    return registered is None or registered.disabled


@callback
def async_clear_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove all of a hub's notices."""
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and entry.entry_id in issue_id:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
