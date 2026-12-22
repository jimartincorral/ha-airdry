"""Persistent storage for active AirDry drying sessions and zone preferences."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOAD_NORMAL, STORAGE_VERSION
from .physics import SessionState, clamp


class AirDryStore:
    """Persist active drying sessions, selected load types, and manual boosts."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass,
            STORAGE_VERSION,
            f"{DOMAIN}.{entry_id}",
        )
        self.sessions: dict[str, SessionState] = {}
        self.load_types: dict[str, str] = {}
        self.manual_boosts: dict[str, bool] = {}

    async def async_load(self) -> None:
        """Load persisted data from disk."""
        raw = await self._store.async_load()
        if not isinstance(raw, dict):
            return

        sessions: dict[str, SessionState] = {}
        for zone_id, payload in raw.get("sessions", {}).items():
            if not isinstance(payload, dict):
                continue
            started_at = dt_util.parse_datetime(str(payload.get("started_at", "")))
            if started_at is None:
                continue
            last_tick_raw = payload.get("last_tick_at")
            last_tick_at = (
                dt_util.parse_datetime(str(last_tick_raw)) if last_tick_raw else None
            )
            sessions[zone_id] = SessionState(
                started_at=dt_util.as_utc(started_at),
                load_type=str(payload.get("load_type", LOAD_NORMAL)),
                progress_pct=clamp(float(payload.get("progress_pct", 0.0)), 0.0, 100.0),
                last_tick_at=dt_util.as_utc(last_tick_at) if last_tick_at else None,
                dry_event_sent=bool(payload.get("dry_event_sent", False)),
                rain_alert_sent=bool(payload.get("rain_alert_sent", False)),
                last_primary_advice=payload.get("last_primary_advice"),
            )

        self.sessions = sessions
        self.load_types = {
            str(k): str(v) for k, v in raw.get("load_types", {}).items()
        }
        self.manual_boosts = {
            str(k): bool(v) for k, v in raw.get("manual_boosts", {}).items()
        }

    async def async_save(self) -> None:
        """Save current state to disk."""
        payload = {
            "sessions": {
                zone_id: {
                    "started_at": session.started_at.isoformat(),
                    "load_type": session.load_type,
                    "progress_pct": round(session.progress_pct, 2),
                    "last_tick_at": (
                        session.last_tick_at.isoformat() if session.last_tick_at else None
                    ),
                    "dry_event_sent": session.dry_event_sent,
                    "rain_alert_sent": session.rain_alert_sent,
                    "last_primary_advice": session.last_primary_advice,
                }
                for zone_id, session in self.sessions.items()
            },
            "load_types": self.load_types,
            "manual_boosts": self.manual_boosts,
        }
        await self._store.async_save(payload)

    def prune_unknown_zones(self, valid_zone_ids: set[str]) -> bool:
        """Remove entries belonging to deleted zone subentries."""
        changed = False
        for store_dict in (self.sessions, self.load_types, self.manual_boosts):
            stale = [zid for zid in store_dict if zid not in valid_zone_ids]
            for zid in stale:
                store_dict.pop(zid, None)
                changed = True
        return changed
