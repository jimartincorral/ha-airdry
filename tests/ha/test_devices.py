"""Tests for suggesting and controlling only what the linked devices can do."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import async_mock_service

from .common import FakeWeather, set_room, setup_hub, zone, zone_data

WARM_AND_HUMID = {"temperature": 24, "humidity": 72}
COLD = {"temperature": 15, "humidity": 50}
HEATED = {"temperature": 20, "humidity": 55}


def _climate(hass: HomeAssistant, entity_id: str, state: str, *modes: str, **attrs: Any) -> None:
    hass.states.async_set(entity_id, state, {"hvac_modes": list(modes), **attrs})


async def _advice(
    hass: HomeAssistant, room: dict[str, float], **devices: Any
) -> tuple[Any, dict[str, str | None], set[str]]:
    """Return the hub, the suggested actions with their entities, and the advice codes."""
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass, **room), **devices))
    advice = zone_data(entry, "Laundry").advice
    actions = {action.action_type: action.entity_id for action in advice.recommended_actions}
    return entry, actions, {item.code for item in advice.items}


async def _apply(hass: HomeAssistant, action_type: str) -> list[tuple[str, dict[str, Any]]]:
    """Apply an action and return the device actions that it called."""
    calls = [
        async_mock_service(hass, *service.split("."))
        for service in (
            "climate.set_hvac_mode",
            "climate.set_temperature",
            "fan.turn_on",
            "humidifier.turn_on",
        )
    ]
    await hass.services.async_call(
        "airdry",
        "apply_recommended_action",
        {"zone": "Laundry", "action_type": action_type},
        blocking=True,
    )
    return [(call.service, dict(call.data)) for service in calls for call in service]


async def test_dry_with_the_ac(hass: HomeAssistant, weather: FakeWeather) -> None:
    _climate(hass, "climate.ac", "off", "off", "cool", "dry")
    entry, actions, codes = await _advice(hass, WARM_AND_HUMID, ac_entity="climate.ac")
    assert actions == {"ac_dry": "climate.ac"}
    assert "turn_on_ac_dry" in codes
    assert zone_data(entry, "Laundry").estimate_normal_boost_hours
    assert await _apply(hass, "ac_dry") == [
        ("set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "dry"})
    ]


async def test_heat_with_the_ac(hass: HomeAssistant, weather: FakeWeather) -> None:
    _climate(hass, "climate.ac", "off", "off", "cool", "heat", supported_features=1)
    _, actions, codes = await _advice(hass, COLD, ac_entity="climate.ac")
    assert actions == {"ac_heat": "climate.ac"}
    assert "turn_on_ac_heat" in codes
    assert await _apply(hass, "ac_heat") == [
        ("set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "heat"}),
        ("set_temperature", {"entity_id": "climate.ac", "temperature": 21.5}),
    ]


@pytest.mark.parametrize(
    ("room", "modes"),
    [
        (WARM_AND_HUMID, ["off", "cool", "heat"]),
        (COLD, ["off", "cool", "dry"]),
        (WARM_AND_HUMID, ["off", "cool"]),
        (COLD, ["off", "cool"]),
    ],
)
async def test_ac_without_the_needed_mode(
    hass: HomeAssistant, weather: FakeWeather, room: dict[str, float], modes: list[str]
) -> None:
    _climate(hass, "climate.ac", "off", *modes)
    entry, actions, codes = await _advice(hass, room, ac_entity="climate.ac")
    assert not actions
    assert not codes & {"turn_on_ac_dry", "turn_on_ac_heat"}
    # The estimate with the devices on doesn't count on it either
    assert zone_data(entry, "Laundry").estimate_normal_boost_hours is None
    with pytest.raises(HomeAssistantError) as error:
        await _apply(hass, "ac_dry")
    assert error.value.translation_key == "no_recommended_action"


async def test_ac_that_only_cools_leaves_the_manual_boost(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    _climate(hass, "climate.ac", "off", "off", "cool")
    entry, actions, _ = await _advice(
        hass, WARM_AND_HUMID, ac_entity="climate.ac", has_manual_boost=True
    )
    assert actions == {"manual_boost_on": None}
    assert await _apply(hass, "manual_boost_on") == []
    assert hass.states.get("switch.laundry_manual_ac_fan_boost").state == "on"


@pytest.mark.parametrize(
    ("modes", "expected"), [(["off", "auto", "heat"], "heat"), (["off", "auto"], "auto")]
)
async def test_raise_the_heating(
    hass: HomeAssistant, weather: FakeWeather, modes: list[str], expected: str
) -> None:
    weather.temperature = 8.0
    weather.set_state("cloudy")
    _climate(hass, "climate.radiator", "off", *modes, supported_features=1)
    _, actions, _ = await _advice(hass, COLD, heater_entities=["climate.radiator"])
    assert actions == {"heating_up": "climate.radiator"}
    assert await _apply(hass, "heating_up") == [
        ("set_hvac_mode", {"entity_id": "climate.radiator", "hvac_mode": expected}),
        ("set_temperature", {"entity_id": "climate.radiator", "temperature": 23.0}),
    ]


@pytest.mark.parametrize(
    ("mode", "hvac_action", "same_as"),
    [
        ("auto", "drying", "dry"),
        ("auto", "cooling", "cool"),
        ("auto", "idle", "off"),
        ("auto", None, "cool"),
        ("heat_cool", "heating", "heat"),
        ("heat_cool", "idle", "off"),
    ],
)
async def test_ac_that_picks_its_own_mode(
    hass: HomeAssistant, weather: FakeWeather, mode: str, hvac_action: str | None, same_as: str
) -> None:
    """It counts as doing what it reports."""
    rates = []
    for state, attrs in ((mode, {"hvac_action": hvac_action}), (same_as, {})):
        _climate(hass, "climate.ac", state, "off", "cool", "dry", "heat", mode, **attrs)
        entry, *_ = await _advice(hass, HEATED, ac_entity="climate.ac")
        rates.append(zone_data(entry, "Laundry").rate_pct_h)
        assert await hass.config_entries.async_remove(entry.entry_id)
    assert rates[0] == rates[1]


@pytest.mark.parametrize(("target_temp_low", "heating"), [(23, True), (18, False)])
async def test_thermostat_with_a_temperature_range(
    hass: HomeAssistant, weather: FakeWeather, target_temp_low: float, heating: bool
) -> None:
    rates = []
    for mode in ("heat_cool", "off"):
        _climate(
            hass,
            "climate.home",
            mode,
            "off",
            "heat_cool",
            target_temp_low=target_temp_low,
            target_temp_high=26,
        )
        entry, *_ = await _advice(hass, HEATED, heater_entities=["climate.home"])
        rates.append(zone_data(entry, "Laundry").rate_pct_h)
        assert await hass.config_entries.async_remove(entry.entry_id)
    assert (rates[0] > rates[1]) is heating


async def test_heating_without_a_target_temperature(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    weather.temperature = 8.0
    weather.set_state("cloudy")
    _climate(hass, "climate.radiator", "off", "off", "heat", supported_features=0)
    await _advice(hass, COLD, heater_entities=["climate.radiator"])
    assert await _apply(hass, "heating_up") == [
        ("set_hvac_mode", {"entity_id": "climate.radiator", "hvac_mode": "heat"})
    ]


@pytest.mark.parametrize("can_turn_off", [True, False])
async def test_turn_off_heating_with_the_window_open(
    hass: HomeAssistant, weather: FakeWeather, can_turn_off: bool
) -> None:
    weather.temperature = 5.0
    weather.set_state("cloudy")
    hass.states.async_set("binary_sensor.window", "on")
    modes = ["off", "heat"] if can_turn_off else ["heat"]
    _climate(hass, "climate.radiator", "heat", *modes, temperature=23)
    _, actions, codes = await _advice(
        hass,
        HEATED,
        heater_entities=["climate.radiator"],
        window_sensors=["binary_sensor.window"],
    )
    # The advice helps either way, but only some radiators can do it from here
    assert "turn_off_heating_window" in codes
    assert ("heating_off" in actions) is can_turn_off
    if can_turn_off:
        assert await _apply(hass, "heating_off") == [
            ("set_hvac_mode", {"entity_id": "climate.radiator", "hvac_mode": "off"})
        ]


async def test_devices_that_are_unavailable(hass: HomeAssistant, weather: FakeWeather) -> None:
    hass.states.async_set("fan.ceiling", "unavailable")
    hass.states.async_set("fan.stand", "off")
    hass.states.async_set("humidifier.dryer", "unavailable")
    entry, actions, codes = await _advice(
        hass,
        WARM_AND_HUMID,
        fan_entities=["fan.ceiling", "fan.stand"],
        dehumidifier_entity="humidifier.dryer",
    )
    assert codes >= {"turn_on_fan", "turn_on_dehumidifier"}
    assert actions == {"fan_on": "fan.stand"}
    assert await _apply(hass, "fan_on") == [("turn_on", {"entity_id": "fan.stand"})]

    hass.states.async_set("humidifier.dryer", "off")
    await entry.runtime_data.async_refresh()
    assert await _apply(hass, "dehumidifier_on") == [
        ("turn_on", {"entity_id": "humidifier.dryer"})
    ]
