"""Tests for the texts of the setup forms."""

import json
from pathlib import Path

import pytest

from custom_components.airdry import config_flow
from custom_components.airdry.const import DOMAIN

STRINGS = json.loads(
    (Path(__file__).parents[2] / "custom_components" / DOMAIN / "strings.json").read_text(
        encoding="utf-8"
    )
)
HUB = STRINGS["config"]["step"]
ZONE = STRINGS["config_subentries"]["zone"]["step"]


@pytest.mark.parametrize(
    ("schema", "step"),
    [
        (config_flow._hub_schema(), HUB["user"]),
        (config_flow._hub_schema(include_name=False), HUB["reconfigure"]),
        (config_flow._zone_base_schema(), ZONE["user"]),
        (config_flow._indoor_schema(), ZONE["indoor"]),
        (config_flow._outdoor_schema(), ZONE["outdoor"]),
    ],
    ids=["hub", "hub_reconfigure", "zone", "indoor", "outdoor"],
)
def test_form_fields_match_the_texts(schema, step) -> None:
    assert {str(field) for field in schema.schema} == set(step["data"])
