"""Helpers for tests that run AirDry inside a real Home Assistant instance."""

from __future__ import annotations

from datetime import timedelta
from types import MappingProxyType
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airdry.const import DOMAIN
from custom_components.airdry.coordinator import AirDryCoordinator, ZoneRuntimeData

WEATHER = "weather.home"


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
        self.rain_hours: set[int] = set()
        self.forecast_available = True

    def set_state(self, condition: str) -> None:
        """Publish the entity state with the current readings."""
        attrs: dict[str, Any] = {}
        if condition != "unavailable":
            attrs = {
                "temperature": self.temperature,
                "wind_speed": self.wind_speed,
                **self.units,
            }
            if self.humidity is not None:
                attrs["humidity"] = self.humidity
        self.hass.states.async_set(self.entity_id, condition, attrs)

    def forecast(self) -> list[dict[str, Any]]:
        """Return 48 hourly rows starting at the current hour."""
        start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        rows = []
        for hour in range(48):
            rain = hour in self.rain_hours
            row: dict[str, Any] = {
                "datetime": (start + timedelta(hours=hour)).isoformat(),
                "temperature": self.temperature,
                "wind_speed": self.wind_speed,
                "condition": "rainy" if rain else "cloudy",
                "precipitation": 2.0 if rain else self.precipitation,
                "precipitation_probability": 90 if rain else 0,
            }
            if self.humidity is not None:
                row["humidity"] = self.humidity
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
        if zone_data(entry, name).progress_pct >= 100.0:
            return
        await advance(hass, freezer, entry, 10)
    raise AssertionError(f"{name} never dried")
