"""AirDry integration for Home Assistant."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_ACTION_TYPE,
    ATTR_ENTRY_ID,
    ATTR_FEEDBACK,
    ATTR_FROM_ZONE,
    ATTR_INITIAL_PROGRESS,
    ATTR_LABEL,
    ATTR_LOAD_TYPE,
    ATTR_REPLACE_EXISTING,
    ATTR_SESSION_ID,
    ATTR_TO_ZONE,
    ATTR_ZONE,
    DOMAIN,
    FEEDBACK_NONE,
    FEEDBACK_OPTIONS,
    LOAD_TYPES,
    SERVICE_APPLY_RECOMMENDED_ACTION,
    SERVICE_EVALUATE,
    SERVICE_FINISH_DRYING,
    SERVICE_MOVE_DRYING,
    SERVICE_RESET_CALIBRATION,
    SERVICE_START_DRYING,
)
from .coordinator import AirDryCoordinator

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.SWITCH,
]

type AirDryConfigEntry = ConfigEntry[AirDryCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_SERVICE_START_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ZONE): cv.string,
        vol.Optional(ATTR_LOAD_TYPE): vol.In(LOAD_TYPES),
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
        raise HomeAssistantError("No AirDry hub is currently loaded")

    if entry_id:
        for coord in coordinators:
            if coord.entry.entry_id == entry_id:
                return coord
        raise ServiceValidationError(f"Unknown AirDry entry_id: {entry_id}")

    if session_id:
        for coord in coordinators:
            try:
                coord.find_session(session_id)
                return coord
            except ServiceValidationError:
                continue
        raise ServiceValidationError(f"Unknown AirDry session_id: {session_id}")

    if zone_ref:
        for coord in coordinators:
            try:
                coord.resolve_zone_id(zone_ref)
                return coord
            except ServiceValidationError:
                continue
        raise ServiceValidationError(f"Unknown AirDry zone: {zone_ref}")

    return coordinators[0]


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

    async def _handle_evaluate(call: ServiceCall) -> ServiceResponse:
        zone_ref = call.data.get(ATTR_ZONE)
        coord = _resolve_coordinator(hass, call.data.get(ATTR_ENTRY_ID), zone_ref=zone_ref)
        coord._force_forecast_refresh = True  # noqa: SLF001
        await coord.async_refresh()
        return coord.build_evaluation_payload(zone_ref)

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
    entry.runtime_data.async_shutdown_listeners()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
