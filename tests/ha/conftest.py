"""Fixtures for tests that run AirDry inside a real Home Assistant instance."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant

from .common import FakeWeather


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration from this repository."""


@pytest.fixture
def weather(hass: HomeAssistant) -> FakeWeather:
    """Provide a working metric weather entity with an hourly forecast."""
    fake = FakeWeather(hass)
    fake.register()
    return fake
