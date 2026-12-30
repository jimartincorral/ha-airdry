"""Diagnostics support for AirDry."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import SUBENTRY_TYPE_ZONE


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return non-sensitive diagnostics for an AirDry config entry."""
    coordinator = entry.runtime_data
    return {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "subentries": [
            {
                "subentry_id": sub.subentry_id,
                "title": sub.title,
                "data": dict(sub.data),
            }
            for sub in entry.subentries.values()
            if sub.subentry_type == SUBENTRY_TYPE_ZONE
        ],
        "snapshot": coordinator.build_evaluation_payload() if coordinator.data else None,
        "history": coordinator.build_history_payload(),
    }
