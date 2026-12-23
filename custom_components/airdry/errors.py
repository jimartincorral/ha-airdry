"""Translated errors for AirDry actions."""

from __future__ import annotations

from typing import Any

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN


def action_error(key: str, **placeholders: Any) -> HomeAssistantError:
    """Return an error for an action that can't be done right now."""
    return HomeAssistantError(**_translation(key, placeholders))


def input_error(key: str, **placeholders: Any) -> ServiceValidationError:
    """Return an error for an action called with wrong data."""
    return ServiceValidationError(**_translation(key, placeholders))


def _translation(key: str, placeholders: dict[str, Any]) -> dict[str, Any]:
    return {
        "translation_domain": DOMAIN,
        "translation_key": key,
        "translation_placeholders": {name: str(value) for name, value in placeholders.items()},
    }
