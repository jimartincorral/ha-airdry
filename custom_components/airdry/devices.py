"""What the devices linked to a zone can do, and how to control them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODES,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State

from .advisor import RecommendedAction
from .const import (
    ACTION_AC_DRY,
    ACTION_AC_HEAT,
    ACTION_DEHUMIDIFIER_ON,
    ACTION_FAN_ON,
    ACTION_HEATING_OFF,
    ACTION_HEATING_UP,
)
from .errors import action_error
from .units import celsius_to_climate

# What an AC that picks its own mode is doing -> the mode that does the same
_ACTION_MODES: dict[str, HVACMode] = {
    HVACAction.COOLING: HVACMode.COOL,
    HVACAction.DEFROSTING: HVACMode.HEAT,
    HVACAction.DRYING: HVACMode.DRY,
    HVACAction.FAN: HVACMode.FAN_ONLY,
    HVACAction.HEATING: HVACMode.HEAT,
    HVACAction.IDLE: HVACMode.OFF,
    HVACAction.OFF: HVACMode.OFF,
    HVACAction.PREHEATING: HVACMode.HEAT,
}


def active_ac_mode(hass: HomeAssistant, entity_id: str | None) -> str:
    """Return the mode an AC is running in, or "off" if it isn't running.

    An AC that picks its own mode counts as doing what it reports, or as cooling or
    heating if it reports nothing.
    """
    state = hass.states.get(entity_id) if entity_id else None
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return HVACMode.OFF.value
    if state.state not in (HVACMode.AUTO, HVACMode.HEAT_COOL):
        return state.state
    action = state.attributes.get(ATTR_HVAC_ACTION)
    return _ACTION_MODES.get(action, HVACMode.HEAT_COOL).value


def first_available(hass: HomeAssistant, entity_ids: Iterable[str | None]) -> str | None:
    """Return the first entity that can be controlled right now."""
    for entity_id in entity_ids:
        state = hass.states.get(entity_id) if entity_id else None
        if state is not None and state.state != STATE_UNAVAILABLE:
            return entity_id
    return None


def supports_mode(hass: HomeAssistant, entity_id: str | None, mode: HVACMode) -> bool:
    """Return False if a climate device is known not to have a mode."""
    state = hass.states.get(entity_id) if entity_id else None
    modes = state.attributes.get(ATTR_HVAC_MODES) if state else None
    return modes is None or mode in modes


def heating_mode(hass: HomeAssistant, entity_id: str | None) -> HVACMode | None:
    """Return the mode in which a radiator heats to a target, or None if it has none."""
    modes = (HVACMode.HEAT, HVACMode.AUTO, HVACMode.HEAT_COOL)
    return next((mode for mode in modes if supports_mode(hass, entity_id, mode)), None)


async def async_run_action(hass: HomeAssistant, action: RecommendedAction) -> None:
    """Control the device of a recommended action."""
    entity_id = action.entity_id
    if entity_id and action.action_type == ACTION_AC_DRY:
        await _async_set_climate(hass, entity_id, HVACMode.DRY)
    elif entity_id and action.action_type == ACTION_AC_HEAT:
        await _async_set_climate(hass, entity_id, HVACMode.HEAT, action.target_temp)
    elif entity_id and action.action_type == ACTION_HEATING_UP:
        await _async_set_climate(
            hass, entity_id, heating_mode(hass, entity_id), action.target_temp
        )
    elif entity_id and action.action_type == ACTION_HEATING_OFF:
        await _async_set_climate(hass, entity_id, HVACMode.OFF)
    elif entity_id and action.action_type == ACTION_FAN_ON:
        await _async_call(hass, "fan", "turn_on", entity_id)
    elif entity_id and action.action_type == ACTION_DEHUMIDIFIER_ON:
        await _async_call(hass, "humidifier", "turn_on", entity_id)
    else:
        raise action_error("unsupported_action", action=action.action_type)


async def _async_set_climate(
    hass: HomeAssistant,
    entity_id: str,
    mode: HVACMode | None,
    target_temp_c: float | None = None,
) -> None:
    if mode is not None:
        await _async_call(hass, "climate", "set_hvac_mode", entity_id, hvac_mode=mode.value)
    if target_temp_c is not None and _has_target_temperature(hass.states.get(entity_id)):
        await _async_call(
            hass,
            "climate",
            "set_temperature",
            entity_id,
            temperature=celsius_to_climate(hass, target_temp_c),
        )


def _has_target_temperature(state: State | None) -> bool:
    """Return False if a climate device is known not to take a single target temperature."""
    features = state.attributes.get(ATTR_SUPPORTED_FEATURES) if state else None
    return features is None or bool(features & ClimateEntityFeature.TARGET_TEMPERATURE)


async def _async_call(
    hass: HomeAssistant, domain: str, service: str, entity_id: str, **data: Any
) -> None:
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )
