"""Tests for choosing zones from a list, which gives actions a device ID."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import selector
from homeassistant.util.yaml import load_yaml_dict

from custom_components.airdry.const import DOMAIN, MAX_SESSIONS_PER_ZONE, MODEL_ZONE

from .common import (
    BLUEPRINTS,
    FakeWeather,
    set_room,
    setup_hub,
    zone,
    zone_data,
    zone_device,
    zone_id,
)

SERVICES = BLUEPRINTS.parents[2] / "custom_components" / "airdry" / "services.yaml"


async def _call(hass: HomeAssistant, action: str, **data: str) -> dict:
    return await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=True
    )


async def test_actions_accept_devices(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    terrace, laundry = zone_device(hass, entry, "Terrace"), zone_device(hass, entry, "Laundry")

    started = await _call(hass, "start_drying", zone=terrace)
    assert started["zone_id"] == zone_id(entry, "Terrace")
    await _call(hass, "update_load", zone=terrace, label="Towels")
    await _call(hass, "move_drying", from_zone=terrace, to_zone=laundry)
    assert zone_data(entry, "Laundry").sessions[0].label == "Towels"
    evaluated = await _call(hass, "evaluate", zone=laundry)
    assert evaluated["name"] == "Laundry"
    kept = await _call(hass, "keep_drying", zone=laundry)
    assert kept["session"]["label"] == "Towels"
    await _call(hass, "reset_calibration", zone=laundry)
    closed = await _call(hass, "finish_drying", zone=laundry)
    assert closed["zone_name"] == "Laundry"

    # Names and subentry IDs still work
    for ref in ("terrace", zone_id(entry, "Terrace")):
        started = await _call(hass, "start_drying", zone=ref)
        assert started["name"] == "Terrace"


async def test_device_finds_its_hub(hass: HomeAssistant, weather: FakeWeather) -> None:
    """Two hubs can have a zone with the same name."""
    home = await setup_hub(hass, zone("Terrace", "outdoor"))
    cabin = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Porch", "outdoor"))

    await _call(hass, "start_drying", zone=zone_device(hass, cabin, "Terrace"))
    assert not home.runtime_data.data.sessions
    assert len(cabin.runtime_data.data.sessions) == 1

    # Loads stay in their hub, and the error names the zone instead of its device ID
    with pytest.raises(ServiceValidationError) as error:
        await _call(
            hass,
            "move_drying",
            from_zone=zone_device(hass, home, "Terrace"),
            to_zone=zone_device(hass, cabin, "Porch"),
        )
    assert error.value.translation_placeholders == {"zone": "Porch"}


async def test_errors_name_the_zone(hass: HomeAssistant, weather: FakeWeather) -> None:
    """An error with a device ID would tell the user nothing."""
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Porch", "outdoor"))
    terrace, porch = zone_device(hass, entry, "Terrace"), zone_device(hass, entry, "Porch")

    async def fails(action: str, **data: str) -> tuple[str | None, str]:
        with pytest.raises(ServiceValidationError) as error:
            await _call(hass, action, **data)
        assert error.value.translation_placeholders
        return error.value.translation_key, error.value.translation_placeholders["zone"]

    assert await fails("finish_drying", zone=terrace) == ("no_active_load", "Terrace")
    assert await fails("keep_drying", zone=terrace) == ("no_active_load", "Terrace")
    for _ in range(MAX_SESSIONS_PER_ZONE):
        started = await _call(hass, "start_drying", zone=terrace)
    assert await fails("start_drying", zone=terrace) == ("too_many_loads", "Terrace")
    assert await fails("update_load", zone=terrace, label="x") == ("several_loads", "Terrace")
    load = started["session"]["session_id"]
    assert await fails("finish_drying", zone=porch, session_id=load) == (
        "session_not_in_zone",
        "Porch",
    )
    await _call(hass, "start_drying", zone=porch)
    assert await fails("move_drying", from_zone=porch, to_zone=terrace) == (
        "too_many_loads",
        "Terrace",
    )


async def test_the_hub_is_not_a_zone(hass: HomeAssistant, weather: FakeWeather) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    hub = next(device for device in devices if (DOMAIN, entry.entry_id) in device.identifiers)
    with pytest.raises(ServiceValidationError) as error:
        await _call(hass, "start_drying", zone=hub.id)
    assert error.value.translation_key == "unknown_zone"


async def test_lists_offer_the_zones(hass: HomeAssistant, weather: FakeWeather) -> None:
    """The lists filter by model, so it has to match the zone devices."""
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    device = dr.async_get(hass).async_get(zone_device(hass, entry, "Terrace"))
    assert device is not None
    assert device.model == MODEL_ZONE

    expected = {"device": {"filter": [{"integration": DOMAIN, "model": MODEL_ZONE}]}}
    fields = [
        field
        for service in load_yaml_dict(str(SERVICES)).values()
        for name, field in service["fields"].items()
        if name in ("zone", "from_zone", "to_zone")
    ]
    assert len(fields) == 10
    blueprint = (BLUEPRINTS / "mobile_app_drying_flow.yaml").read_text(encoding="utf-8")
    assert blueprint.count(f"model: {MODEL_ZONE}") == 3
    for field in fields:
        assert field["selector"] == expected
        selector(field["selector"])
