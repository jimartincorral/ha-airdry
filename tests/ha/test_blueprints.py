"""Render the blueprint message templates with real evaluate payloads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template
from homeassistant.util.yaml import load_yaml

from .common import FakeWeather, advance, set_room, setup_hub, zone

BLUEPRINTS = Path(__file__).parents[2] / "blueprints" / "automation" / "airdry"


def _templates(node: Any, key: str) -> list[str]:
    """Collect every string value stored under key, at any depth."""
    if isinstance(node, list):
        return [found for item in node for found in _templates(item, key)]
    if not isinstance(node, dict):
        return []
    own = [node[key]] if isinstance(node.get(key), str) else []
    return own + [found for value in node.values() for found in _templates(value, key)]


@pytest.mark.parametrize(
    ("file_name", "key", "copies"),
    [
        ("telegram_drying_flow.yaml", "cmp_lines", 3),
        ("telegram_drying_flow.yaml", "status_text", 4),
        ("mobile_app_drying_flow.yaml", "summary_lines", 1),
    ],
)
async def test_messages_for_zones_with_and_without_data(
    hass: HomeAssistant,
    weather: FakeWeather,
    freezer: FrozenDateTimeFactory,
    file_name: str,
    key: str,
    copies: int,
) -> None:
    weather.forecast_available = False
    weather.set_state("unavailable")
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    await advance(hass, freezer, entry, 10)
    await entry.runtime_data.async_start_drying("Terrace")
    await entry.runtime_data.async_start_drying("Laundry")
    evaluation = entry.runtime_data.build_evaluation_payload()

    templates = _templates(load_yaml(BLUEPRINTS / file_name), key)
    assert len(templates) == copies
    for template in templates:
        text = Template(template, hass).async_render(
            {"eval_data": evaluation, "sessions": evaluation["sessions"]}
        )
        assert "Terrace" in text
        assert "Laundry" in text
        assert "None" not in text
        assert "no data" in text or "Waiting for sensor or weather data" in text
        assert "20.0 °C" in text or key == "summary_lines"
