"""Helpers for tests that run AirDry inside a real Home Assistant instance."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airdry.const import DOMAIN
from custom_components.airdry.coordinator import (
    AirDryCoordinator,
    ZoneRuntimeData,
    zone_identifier,
)

WEATHER = "weather.home"
BLUEPRINTS = Path(__file__).parents[2] / "blueprints" / "automation" / "airdry"


class FakeWeather:
    """A weather entity plus an hourly weather.get_forecasts response."""

    def __init__(self, hass: HomeAssistant, entity_id: str = WEATHER) -> None:
        self.hass = hass
        self.entity_id = entity_id
        self.temperature: float = 20.0
        self.humidity: float | None = 50.0
        self.wind_speed: float = 10.0
        self.precipitation: float = 0.0
        self.units: dict[str, str] = {}
        self.uv_index: float | None = None
        self.cloud_coverage: float | None = None
        self.sky = "cloudy"  # Forecast condition of hours without rain
        self.rain_hours: set[int] = set()
        self.forecast_hours = range(48)
        self.forecast_available = True
        self.hourly = True

    def set_state(self, condition: str) -> None:
        """Publish the entity state with the current readings."""
        feature = WeatherEntityFeature.FORECAST_HOURLY if self.hourly else 0
        attrs: dict[str, Any] = {"supported_features": int(feature)}
        if condition not in ("unavailable", "unknown"):
            attrs |= {
                "temperature": self.temperature,
                "wind_speed": self.wind_speed,
                **self.units,
            }
            attrs |= self._optional_values()
        self.hass.states.async_set(self.entity_id, condition, attrs)

    def _optional_values(self) -> dict[str, float]:
        """Return the values that not all weather providers have."""
        values = {
            "humidity": self.humidity,
            "uv_index": self.uv_index,
            "cloud_coverage": self.cloud_coverage,
        }
        return {key: value for key, value in values.items() if value is not None}

    def forecast(self) -> list[dict[str, Any]]:
        """Return a row for each of the forecast hours, counted from the current hour."""
        start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        rows = []
        for hour in self.forecast_hours:
            rain = hour in self.rain_hours
            row: dict[str, Any] = {
                "datetime": (start + timedelta(hours=hour)).isoformat(),
                "temperature": self.temperature,
                "wind_speed": self.wind_speed,
                "condition": "rainy" if rain else self.sky,
                "precipitation": 2.0 if rain else self.precipitation,
                "precipitation_probability": 90 if rain else 0,
                **self._optional_values(),
            }
            rows.append(row)
        return rows

    async def async_handle_forecast(self, call: ServiceCall) -> dict[str, Any]:
        """Answer weather.get_forecasts."""
        if not self.forecast_available:
            return {}
        return {self.entity_id: {"forecast": self.forecast()}}

    def register(self) -> None:
        """Register the forecast action and publish a dry state."""
        self.hass.services.async_register(
            "weather",
            "get_forecasts",
            self.async_handle_forecast,
            supports_response=SupportsResponse.ONLY,
        )
        self.set_state("cloudy")


def zone(name: str, zone_type: str, **data: Any) -> ConfigSubentryData:
    """Build a drying zone subentry."""
    return ConfigSubentryData(
        data=MappingProxyType({"zone_type": zone_type, **data}),
        subentry_type="zone",
        title=name,
        unique_id=name.lower(),
    )


def set_room(
    hass: HomeAssistant,
    key: str = "room",
    temperature: float = 20.0,
    humidity: float = 55.0,
    unit: str = "°C",
) -> dict[str, str]:
    """Publish room sensors and return the matching zone configuration."""
    temp_id = f"sensor.{key}_temperature"
    hum_id = f"sensor.{key}_humidity"
    hass.states.async_set(
        temp_id,
        str(temperature),
        {"unit_of_measurement": unit, "device_class": "temperature"},
    )
    hass.states.async_set(
        hum_id, str(humidity), {"unit_of_measurement": "%", "device_class": "humidity"}
    )
    return {"temp_sensor": temp_id, "humidity_sensor": hum_id}


async def setup_hub(
    hass: HomeAssistant, *zones: ConfigSubentryData, **data: Any
) -> MockConfigEntry:
    """Set up an AirDry hub with the given zones."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="AirDry",
        data={"name": "AirDry", "weather_entity": WEATHER, **data},
        subentries_data=zones,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def zone_id(entry: MockConfigEntry, name: str) -> str:
    """Return the subentry ID of a zone."""
    return next(s.subentry_id for s in entry.subentries.values() if s.title == name)


def zone_device(hass: HomeAssistant, entry: MockConfigEntry, name: str) -> str:
    """Return the device ID of a zone."""
    identifier = zone_identifier(entry.entry_id, zone_id(entry, name))
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return next(device.id for device in devices if identifier in device.identifiers)


def zone_data(entry: MockConfigEntry, name: str) -> ZoneRuntimeData:
    """Return the latest snapshot of a zone."""
    coordinator: AirDryCoordinator = entry.runtime_data
    return coordinator.data.zones[zone_id(entry, name)]


async def advance(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
    minutes: int,
    step: int = 10,
) -> None:
    """Move time forward, refreshing at the default update interval."""
    for _ in range(minutes // step):
        freezer.tick(timedelta(minutes=step))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()


async def advance_until_dry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, entry: MockConfigEntry, name: str
) -> None:
    """Move time forward until every load in the zone is estimated dry."""
    for _ in range(300):
        if zone_data(entry, name).status == "dry":
            return
        await advance(hass, freezer, entry, 10)
    raise AssertionError(f"{name} never dried")


async def settle(hass: HomeAssistant) -> None:
    """Wait for automations, including ones triggered by the actions of others.

    Event triggers run in the next loop iteration, which async_block_till_done
    doesn't wait for.
    """
    for _ in range(4):
        await hass.async_block_till_done()


async def setup_blueprint(
    hass: HomeAssistant, config_dir: Path, file_name: str, *inputs: dict[str, Any]
) -> list[str]:
    """Create one automation per set of inputs from a blueprint in this repository."""
    folder = config_dir / "blueprints" / "automation" / "airdry"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(BLUEPRINTS / file_name, folder)
    hass.config.config_dir = str(config_dir)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "id": f"airdry_{number}",
                    "alias": f"AirDry {number}",
                    "use_blueprint": {"path": f"airdry/{file_name}", "input": values},
                }
                for number, values in enumerate(inputs, 1)
            ]
        },
    )
    await hass.async_block_till_done()
    entity_ids = [f"automation.airdry_{number}" for number in range(1, len(inputs) + 1)]
    for entity_id in entity_ids:
        assert (state := hass.states.get(entity_id)) and state.state == "on"
    return entity_ids
