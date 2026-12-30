"""AirDry integration for Home Assistant."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_ACTION_TYPE,
    ATTR_ENTRY_ID,
    ATTR_FEEDBACK,
    ATTR_FROM_ZONE,
    ATTR_INITIAL_PROGRESS,
    ATTR_LABEL,
    ATTR_LOAD_SIZE,
    ATTR_LOAD_TYPE,
    ATTR_REPLACE_EXISTING,
    ATTR_SESSION_ID,
    ATTR_SPIN_SPEED,
    ATTR_TO_ZONE,
    ATTR_ZONE,
    DOMAIN,
    FEEDBACK_NONE,
    FEEDBACK_OPTIONS,
    LOAD_SIZES,
    LOAD_TYPES,
    MAX_SPIN_SPEED,
    MIN_SPIN_SPEED,
    SERVICE_APPLY_RECOMMENDED_ACTION,
    SERVICE_EVALUATE,
    SERVICE_FINISH_DRYING,
    SERVICE_GET_HISTORY,
    SERVICE_KEEP_DRYING,
    SERVICE_MOVE_DRYING,
    SERVICE_RESET_CALIBRATION,
    SERVICE_START_DRYING,
    SERVICE_UPDATE_LOAD,
)
from .coordinator import AirDryCoordinator, select_best_zone, unknown_zone_error
from .errors import action_error, input_error
from .issues import async_clear_issues
from .physics import choose_start
from .storage import AirDryHistory, AirDryStore

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.SWITCH,
]

type AirDryConfigEntry = ConfigEntry[AirDryCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_SPIN_SPEED = vol.All(vol.Coerce(int), vol.Range(min=MIN_SPIN_SPEED, max=MAX_SPIN_SPEED))

_SERVICE_START_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_LOAD_TYPE): vol.In(LOAD_TYPES),
        vol.Optional(ATTR_LOAD_SIZE): vol.In(LOAD_SIZES),
        vol.Optional(ATTR_SPIN_SPEED): _SPIN_SPEED,
        vol.Optional(ATTR_INITIAL_PROGRESS, default=0.0): vol.All(
            vol.Coerce(float), vol.Range(min=0.0, max=100.0)
        ),
        vol.Optional(ATTR_LABEL): cv.string,
        vol.Optional(ATTR_REPLACE_EXISTING, default=False): cv.boolean,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_MOVE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_FROM_ZONE): cv.string,
        vol.Optional(ATTR_SESSION_ID): cv.string,
        vol.Required(ATTR_TO_ZONE): cv.string,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_FINISH_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_SESSION_ID): cv.string,
        vol.Optional(ATTR_FEEDBACK, default=FEEDBACK_NONE): vol.In(FEEDBACK_OPTIONS),
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_KEEP_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_SESSION_ID): cv.string,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_UPDATE_LOAD_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional(ATTR_ZONE): cv.string,
            vol.Optional(ATTR_SESSION_ID): cv.string,
            vol.Optional(ATTR_LOAD_TYPE): vol.In(LOAD_TYPES),
            vol.Optional(ATTR_LOAD_SIZE): vol.In(LOAD_SIZES),
            vol.Optional(ATTR_SPIN_SPEED): _SPIN_SPEED,
            vol.Optional(ATTR_LABEL): cv.string,
            vol.Optional(ATTR_ENTRY_ID): cv.string,
        }
    ),
    cv.has_at_least_one_key(ATTR_LOAD_TYPE, ATTR_LOAD_SIZE, ATTR_SPIN_SPEED, ATTR_LABEL),
)
_SERVICE_HISTORY_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_EVALUATE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_ACTION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_ACTION_TYPE): cv.string,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)
_SERVICE_RESET_CAL_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_ENTRY_ID): cv.string,
    }
)


def _get_coordinators(hass: HomeAssistant) -> list[AirDryCoordinator]:
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if hasattr(entry, "runtime_data") and isinstance(entry.runtime_data, AirDryCoordinator)
    ]


def _resolve_coordinator(
    hass: HomeAssistant,
    entry_id: str | None = None,
    zone_ref: str | None = None,
    session_id: str | None = None,
) -> AirDryCoordinator:
    coordinators = _get_coordinators(hass)
    if not coordinators:
        raise action_error("no_hub")

    if entry_id:
        for coord in coordinators:
            if coord.entry.entry_id == entry_id:
                return coord
        raise input_error("unknown_hub", entry_id=entry_id)

    if session_id:
        for coord in coordinators:
            try:
                coord.find_session(session_id)
                return coord
            except ServiceValidationError:
                continue
        raise input_error("unknown_session", session_id=session_id)

    if zone_ref:
        for coord in coordinators:
            try:
                coord.resolve_zone_id(zone_ref)
                return coord
            except ServiceValidationError:
                continue
        raise unknown_zone_error(hass, zone_ref)

    return coordinators[0]


def _merge_evaluations(coordinators: list[AirDryCoordinator]) -> dict[str, Any]:
    """Evaluate all hubs as one; each zone and session names its own hub."""
    payloads = [coord.build_evaluation_payload() for coord in coordinators]
    best = select_best_zone(
        zone for coord in coordinators for zone in coord.data.zones.values()
    )
    best_start = choose_start(
        coord.data.best_start for coord in coordinators if coord.data.best_start
    )
    return {
        "entry_id": None,
        "best_zone_id": best.spec.zone_id if best else None,
        "best_zone_name": best.spec.name if best else None,
        "best_start": best_start.as_dict() if best_start else None,
        "active_sessions_count": sum(p["active_sessions_count"] for p in payloads),
        "sessions": [session for p in payloads for session in p["sessions"]],
        "zones": [zone for p in payloads for zone in p["zones"]],
    }


async def async_setup(hass: HomeAssistant, _config: dict) -> bool:
    """Register AirDry domain services."""

    async def _handle_start(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data[ATTR_ZONE]
        coord = _resolve_coordinator(hass, call.data.get(ATTR_ENTRY_ID), zone_ref=zone_ref)
        return await coord.async_start_drying(
            zone_ref,
            load_type=call.data.get(ATTR_LOAD_TYPE),
            initial_progress=call.data.get(ATTR_INITIAL_PROGRESS, 0.0),
            label=call.data.get(ATTR_LABEL),
            replace_existing=call.data.get(ATTR_REPLACE_EXISTING, False),
            load_size=call.data.get(ATTR_LOAD_SIZE),
            spin_speed=call.data.get(ATTR_SPIN_SPEED),
        )

    async def _handle_move(call: ServiceCall) -> ServiceResponse:
        from_zone = call.data.get(ATTR_FROM_ZONE)
        session_id = call.data.get(ATTR_SESSION_ID)
        to_zone = call.data[ATTR_TO_ZONE]
        coord = _resolve_coordinator(
            hass,
            call.data.get(ATTR_ENTRY_ID),
            zone_ref=from_zone,
            session_id=session_id,
        )
        return await coord.async_move_drying(
            to_zone=to_zone,
            from_zone=from_zone,
            session_id=session_id,
        )

    async def _handle_finish(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data.get(ATTR_ZONE)
        session_id = call.data.get(ATTR_SESSION_ID)
        coord = _resolve_coordinator(
            hass,
            call.data.get(ATTR_ENTRY_ID),
            zone_ref=zone_ref,
            session_id=session_id,
        )
        return await coord.async_finish_drying(
            zone_id=zone_ref,
            session_id=session_id,
            feedback=call.data.get(ATTR_FEEDBACK, FEEDBACK_NONE),
        )

    async def _handle_keep(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data.get(ATTR_ZONE)
        session_id = call.data.get(ATTR_SESSION_ID)
        coord = _resolve_coordinator(
            hass,
            call.data.get(ATTR_ENTRY_ID),
            zone_ref=zone_ref,
            session_id=session_id,
        )
        return await coord.async_keep_drying(zone_id=zone_ref, session_id=session_id)

    async def _handle_update_load(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data.get(ATTR_ZONE)
        session_id = call.data.get(ATTR_SESSION_ID)
        coord = _resolve_coordinator(
            hass,
            call.data.get(ATTR_ENTRY_ID),
            zone_ref=zone_ref,
            session_id=session_id,
        )
        return await coord.async_update_load(
            zone_id=zone_ref,
            session_id=session_id,
            load_type=call.data.get(ATTR_LOAD_TYPE),
            label=call.data.get(ATTR_LABEL),
            load_size=call.data.get(ATTR_LOAD_SIZE),
            spin_speed=call.data.get(ATTR_SPIN_SPEED),
        )

    async def _handle_get_history(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data.get(ATTR_ZONE)
        entry_id = call.data.get(ATTR_ENTRY_ID)
        coord = _resolve_coordinator(hass, entry_id, zone_ref=zone_ref)
        if zone_ref or entry_id:
            return coord.build_history_payload(zone_ref)
        payloads = [coord.build_history_payload() for coord in _get_coordinators(hass)]
        loads = [load for payload in payloads for load in payload["loads"]]
        return {
            "loads": sorted(loads, key=lambda load: load["finished_at"], reverse=True),
            "zones": [zone for payload in payloads for zone in payload["zones"]],
        }

    async def _handle_evaluate(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data.get(ATTR_ZONE)
        entry_id = call.data.get(ATTR_ENTRY_ID)
        coord = _resolve_coordinator(hass, entry_id, zone_ref=zone_ref)
        coords = [coord] if zone_ref or entry_id else _get_coordinators(hass)
        for coord in coords:
            coord._force_forecast_refresh = True  # noqa: SLF001
            await coord.async_refresh()
        if len(coords) == 1:
            return coords[0].build_evaluation_payload(zone_ref)
        return _merge_evaluations(coords)

    async def _handle_apply_action(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data[ATTR_ZONE]
        coord = _resolve_coordinator(hass, call.data.get(ATTR_ENTRY_ID), zone_ref=zone_ref)
        return await coord.async_apply_recommended_action(
            zone_ref,
            action_type=call.data.get(ATTR_ACTION_TYPE),
        )

    async def _handle_reset_calibration(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data[ATTR_ZONE]
        coord = _resolve_coordinator(hass, call.data.get(ATTR_ENTRY_ID), zone_ref=zone_ref)
        return await coord.async_reset_calibration(zone_ref)

    if not hass.services.has_service(DOMAIN, SERVICE_START_DRYING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_START_DRYING,
            _handle_start,
            schema=_SERVICE_START_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_MOVE_DRYING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_MOVE_DRYING,
            _handle_move,
            schema=_SERVICE_MOVE_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_FINISH_DRYING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_FINISH_DRYING,
            _handle_finish,
            schema=_SERVICE_FINISH_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_KEEP_DRYING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_KEEP_DRYING,
            _handle_keep,
            schema=_SERVICE_KEEP_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_UPDATE_LOAD):
        hass.services.async_register(
            DOMAIN,
            SERVICE_UPDATE_LOAD,
            _handle_update_load,
            schema=_SERVICE_UPDATE_LOAD_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_GET_HISTORY):
        hass.services.async_register(
            DOMAIN,
            SERVICE_GET_HISTORY,
            _handle_get_history,
            schema=_SERVICE_HISTORY_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_EVALUATE):
        hass.services.async_register(
            DOMAIN,
            SERVICE_EVALUATE,
            _handle_evaluate,
            schema=_SERVICE_EVALUATE_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_APPLY_RECOMMENDED_ACTION):
        hass.services.async_register(
            DOMAIN,
            SERVICE_APPLY_RECOMMENDED_ACTION,
            _handle_apply_action,
            schema=_SERVICE_ACTION_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_RESET_CALIBRATION):
        hass.services.async_register(
            DOMAIN,
            SERVICE_RESET_CALIBRATION,
            _handle_reset_calibration,
            schema=_SERVICE_RESET_CAL_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: AirDryConfigEntry) -> bool:
    """Set up an AirDry hub and its drying zone subentries."""
    coordinator = AirDryCoordinator(hass, entry)
    # Also runs if setup fails from here on
    entry.async_on_unload(coordinator.async_shutdown_listeners)
    await coordinator.async_initialize()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: AirDryConfigEntry) -> None:
    """Reload integration when options or subentries change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AirDryConfigEntry) -> bool:
    """Unload an AirDry config entry."""
    if entry.disabled_by:
        async_clear_issues(hass, entry)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: AirDryConfigEntry) -> None:
    """Delete the loads, history, calibration, and notices of a deleted hub."""
    async_clear_issues(hass, entry)
    await AirDryStore(hass, entry.entry_id).async_remove()
    await AirDryHistory(hass, entry.entry_id).async_remove()
