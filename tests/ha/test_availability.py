"""AirDry must not invent readings when its sources are unavailable."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from pytest_homeassistant_custom_component.common import async_capture_events

from .common import FakeWeather, advance, set_room, setup_hub, zone, zone_data


async def _lose_weather(hass: HomeAssistant, weather: FakeWeather) -> None:
    weather.forecast_available = False
    weather.set_state("unavailable")


async def test_outdoor_zone_without_any_weather(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    await _lose_weather(hass, weather)
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await advance(hass, freezer, entry, 10)  # Past the startup grace period
    coordinator = entry.runtime_data
    started = await coordinator.async_start_drying("Terrace")
    await advance(hass, freezer, entry, 120)

    terrace = zone_data(entry, "Terrace")
    assert not terrace.available
    assert terrace.progress_pct == 0.0
    assert coordinator.data.best_zone_name is None
    for entity_id in (
        "sensor.terrace_drying_time_estimate",
        "sensor.terrace_time_remaining",
        "sensor.terrace_primary_advice",
        "binary_sensor.terrace_rain_risk",
    ):
        assert hass.states.get(entity_id).state == "unavailable", entity_id

    assert started["session"]["time_remaining_hours"] is None
    payload = coordinator.build_evaluation_payload()["zones"][0]
    assert payload["available"] is False
    assert payload["temperature_c"] is None
    assert payload["estimate_normal_hours"] is None
    assert payload["primary_advice"] is None


async def test_recent_forecast_bridges_an_outage(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await _lose_weather(hass, weather)

    await advance(hass, freezer, entry, 5 * 60)
    assert zone_data(entry, "Terrace").available
    assert zone_data(entry, "Terrace").psychrometrics.temp_c == 20.0

    await advance(hass, freezer, entry, 2 * 60)
    assert not zone_data(entry, "Terrace").available


async def test_zone_recovers_with_weather(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    await _lose_weather(hass, weather)
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    await advance(hass, freezer, entry, 10)
    assert not zone_data(entry, "Terrace").available

    weather.forecast_available = True
    weather.set_state("cloudy")
    await advance(hass, freezer, entry, 10)
    assert zone_data(entry, "Terrace").available


async def test_local_sensors_keep_outdoor_zone_available(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    await _lose_weather(hass, weather)
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor", **set_room(hass, "terrace", 24, 40))
    )
    await advance(hass, freezer, entry, 10)

    terrace = zone_data(entry, "Terrace")
    assert terrace.available
    assert terrace.psychrometrics.temp_c == 24.0


async def test_weather_without_humidity_is_not_guessed(
    hass: HomeAssistant, weather: FakeWeather
) -> None:
    weather.humidity = None
    weather.set_state("cloudy")
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    assert not zone_data(entry, "Terrace").available


async def test_no_window_advice_without_outdoor_readings(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """Warm humid room: with a guessed 15 °C outside this used to advise opening the window."""
    await _lose_weather(hass, weather)
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass, "l", 24, 60)))
    await advance(hass, freezer, entry, 10)

    laundry = zone_data(entry, "Laundry")
    assert laundry.available
    assert laundry.outdoor_ah_gm3 is None
    assert laundry.delta_ah_gm3 is None
    assert not {item.code for item in laundry.advice.items} & {
        "open_window",
        "ventilate_briefly",
        "close_window_humid",
        "close_window_cold",
    }


async def test_indoor_zone_without_sensor_gives_no_advice(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set("humidifier.dry", "off")
    room = set_room(hass, "l", 24, 80)
    entry = await setup_hub(
        hass, zone("Laundry", "indoor", dehumidifier_entity="humidifier.dry", **room)
    )
    await entry.runtime_data.async_start_drying("Laundry")
    changed = async_capture_events(hass, "airdry_advice_changed")
    hass.states.async_set(room["humidity_sensor"], "unavailable")
    await advance(hass, freezer, entry, 30)  # Past the 15 minute sensor hold

    laundry = zone_data(entry, "Laundry")
    assert not laundry.available
    assert laundry.advice.recommended_actions == []
    assert hass.states.get("sensor.laundry_primary_advice").state == "unavailable"
    assert hass.states.get("binary_sensor.laundry_mold_risk").state == "unavailable"
    assert not changed


async def test_no_forecast_requests_without_weather_entity(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> None:
    """Home Assistant logs a warning for every request to an entity that isn't there."""
    requests: list[ServiceCall] = []

    async def _forecast(call: ServiceCall) -> dict[str, Any]:
        requests.append(call)
        return await weather.async_handle_forecast(call)

    hass.services.async_register(
        "weather", "get_forecasts", _forecast, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_remove(weather.entity_id)
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    weather.set_state("unavailable")
    await advance(hass, freezer, entry, 10)
    assert not requests

    weather.set_state("cloudy")
    await advance(hass, freezer, entry, 10)
    assert requests
    assert zone_data(entry, "Terrace").available
