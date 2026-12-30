"""Fixtures for tests that run AirDry inside a real Home Assistant instance."""

from __future__ import annotations

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant

from .common import FakeWeather


@pytest.fixture(autouse=True)
def _start_at_night(freezer: FrozenDateTimeFactory) -> None:
    """Start all tests at the same time, and without a sun that moves while they run."""
    freezer.move_to("2026-01-15 06:00:00+00:00")  # 22:00 at the test home


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration from this repository."""


@pytest.fixture
def weather(hass: HomeAssistant) -> FakeWeather:
    """Provide a working metric weather entity with an hourly forecast."""
    fake = FakeWeather(hass)
    fake.register()
    return fake
