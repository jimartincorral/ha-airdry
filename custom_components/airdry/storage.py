"""Persistent storage for active AirDry drying sessions, preferences, and calibration."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    LOAD_NORMAL,
    MAX_AUTO_CALIBRATION_FACTOR,
    MIN_AUTO_CALIBRATION_FACTOR,
    STORAGE_VERSION,
)
from .physics import TOTAL_EFFECTIVE_UNITS, SessionState, clamp, remaining_effective_units


def _parse_session(payload: dict[str, Any]) -> SessionState | None:
    """Deserialize a single SessionState dict, migrating v1.0 payloads safely."""
    started_at = dt_util.parse_datetime(str(payload.get("started_at", "")))
    if started_at is None:
        return None
    last_tick_raw = payload.get("last_tick_at")
    last_tick_at = dt_util.parse_datetime(str(last_tick_raw)) if last_tick_raw else None
    progress_pct = clamp(float(payload.get("progress_pct", 0.0)), 0.0, 100.0)
    raw_delivered = payload.get("delivered_units")
    if raw_delivered is not None:
        delivered_units = max(0.0, float(raw_delivered))
    else:
        delivered_units = max(0.0, TOTAL_EFFECTIVE_UNITS - remaining_effective_units(progress_pct))
    raw_sid = str(payload.get("session_id") or "").strip()
    session_id = raw_sid or uuid4().hex[:8]
    room_ah = payload.get("room_ah_gm3")
    raw_label = payload.get("label")
    label = str(raw_label).strip() if raw_label else None
    return SessionState(
        session_id=session_id,
        label=label,
        started_at=dt_util.as_utc(started_at),
        load_type=str(payload.get("load_type", LOAD_NORMAL)),
        progress_pct=progress_pct,
        delivered_units=delivered_units,
        initial_units=max(0.0, float(payload.get("initial_units", 0.0))),
        units_before_move=max(0.0, float(payload.get("units_before_move", 0.0))),
        uncounted_units=max(0.0, float(payload.get("uncounted_units", 0.0))),
        damp_units=max(0.0, float(payload.get("damp_units", 0.0))),
        room_ah_gm3=float(room_ah) if room_ah is not None else None,
        last_tick_at=dt_util.as_utc(last_tick_at) if last_tick_at else None,
        dry_event_sent=bool(payload.get("dry_event_sent", False)),
        rain_alert_sent=bool(payload.get("rain_alert_sent", False)),
        last_primary_advice=payload.get("last_primary_advice"),
    )


class AirDryStore:
    """Persist multi-load drying sessions, selected load types, boosts, and calibration."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass,
            STORAGE_VERSION,
            f"{DOMAIN}.{entry_id}",
        )
        self.sessions: dict[str, list[SessionState]] = {}
        self.load_types: dict[str, str] = {}
        self.manual_boosts: dict[str, bool] = {}
        self.auto_calibration: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        """Load persisted data from disk (supports both v1.0 dict and v1.1 list schemas)."""
        raw = await self._store.async_load()
        if not isinstance(raw, dict):
            return

        sessions: dict[str, list[SessionState]] = {}
        for zone_id, entry in raw.get("sessions", {}).items():
            zone_list: list[SessionState] = []
            if isinstance(entry, dict):
                parsed = _parse_session(entry)
                if parsed is not None:
                    zone_list.append(parsed)
            elif isinstance(entry, list):
                for item in entry:
                    if not isinstance(item, dict):
                        continue
                    parsed = _parse_session(item)
                    if parsed is not None:
                        zone_list.append(parsed)
            if zone_list:
                sessions[str(zone_id)] = zone_list

        self.sessions = sessions
        self.load_types = {
            str(k): str(v) for k, v in raw.get("load_types", {}).items()
        }
        self.manual_boosts = {
            str(k): bool(v) for k, v in raw.get("manual_boosts", {}).items()
        }

        auto_cal: dict[str, dict[str, Any]] = {}
        for zone_id, cal_payload in raw.get("auto_calibration", {}).items():
            if not isinstance(cal_payload, dict):
                continue
            try:
                factor = clamp(
                    float(cal_payload.get("factor", 1.0)),
                    MIN_AUTO_CALIBRATION_FACTOR,
                    MAX_AUTO_CALIBRATION_FACTOR,
                )
                samples = max(0, int(cal_payload.get("samples", 0)))
            except (TypeError, ValueError):
                continue
            last_updated = cal_payload.get("last_updated")
            auto_cal[str(zone_id)] = {
                "factor": round(factor, 3),
                "samples": samples,
                "last_updated": str(last_updated) if last_updated else None,
            }
        self.auto_calibration = auto_cal

    async def async_save(self) -> None:
        """Save current state to disk."""
        payload = {
            "sessions": {
                zone_id: [
                    {
                        "session_id": session.session_id or uuid4().hex[:8],
                        "label": session.label,
                        "started_at": session.started_at.isoformat(),
                        "load_type": session.load_type,
                        "progress_pct": round(session.progress_pct, 2),
                        "delivered_units": round(session.delivered_units, 3),
                        "initial_units": round(session.initial_units, 3),
                        "units_before_move": round(session.units_before_move, 3),
                        "uncounted_units": round(session.uncounted_units, 3),
                        "damp_units": round(session.damp_units, 3),
                        "room_ah_gm3": (
                            round(session.room_ah_gm3, 2)
                            if session.room_ah_gm3 is not None
                            else None
                        ),
                        "last_tick_at": (
                            session.last_tick_at.isoformat() if session.last_tick_at else None
                        ),
                        "dry_event_sent": session.dry_event_sent,
                        "rain_alert_sent": session.rain_alert_sent,
                        "last_primary_advice": session.last_primary_advice,
                    }
                    for session in zone_sessions
                ]
                for zone_id, zone_sessions in self.sessions.items()
                if zone_sessions
            },
            "load_types": self.load_types,
            "manual_boosts": self.manual_boosts,
            "auto_calibration": self.auto_calibration,
        }
        await self._store.async_save(payload)

    async def async_remove(self) -> None:
        """Delete the file from disk."""
        await self._store.async_remove()

    def prune_unknown_zones(self, valid_zone_ids: set[str], boost_zone_ids: set[str]) -> bool:
        """Remove entries of deleted zones, and boosts of zones without a boost switch."""
        changed = False
        for store_dict, valid_ids in (
            (self.sessions, valid_zone_ids),
            (self.load_types, valid_zone_ids),
            (self.manual_boosts, valid_zone_ids & boost_zone_ids),
            (self.auto_calibration, valid_zone_ids),
        ):
            stale = [zid for zid in store_dict if zid not in valid_ids]
            for zid in stale:
                store_dict.pop(zid, None)
                changed = True
        return changed
