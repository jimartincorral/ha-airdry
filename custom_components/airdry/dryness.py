"""Notice from a room's humidity that the laundry in it is dry (no Home Assistant imports).

Wet laundry keeps a room more humid than it would be by itself. Once it's dry, that stops.
This doesn't depend on how fast AirDry expects laundry to dry, so it can tell when an
estimate was wrong.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .const import (
    DRY_ROOM_SHARE,
    DRY_ROOM_WINDOW_HOURS,
    MIN_LAUNDRY_HUMIDITY_GM3,
    ROOM_FOLLOWS_OUTDOORS_HOURS,
)

_WINDOW = timedelta(hours=DRY_ROOM_WINDOW_HOURS)
_MAX_GAP = timedelta(hours=1)
_MAX_RISE_SHARE = 0.05


@dataclass(slots=True)
class HumidityWatch:
    """How humid the laundry makes a room, in g/m³ of water in the air."""

    session_ids: set[str]
    background_gm3: float  # What the room would have without the laundry
    updated_at: datetime
    indoor_offset_gm3: float | None = None  # How much more that is than outdoors
    peak_gm3: float = 0.0  # Most that the laundry added for a whole window
    dry: bool = False
    found_damp: bool = False  # After it seemed dry, so this room can't tell
    # Not stored; a restart starts a new window
    samples: list[tuple[datetime, float]] = field(default_factory=list)
    undisturbed_since: datetime | None = None

    @classmethod
    def from_dict(cls, stored: dict[str, Any]) -> HumidityWatch:
        """Return the watch that as_dict was made from."""
        return cls(
            **{
                **stored,
                "session_ids": set(stored["session_ids"]),
                "updated_at": datetime.fromisoformat(stored["updated_at"]),
            }
        )

    def as_dict(self) -> dict[str, Any]:
        """Return what has to survive a restart."""
        return {
            "session_ids": sorted(self.session_ids),
            "background_gm3": round(self.background_gm3, 3),
            "updated_at": self.updated_at.isoformat(),
            "indoor_offset_gm3": self.indoor_offset_gm3,
            "peak_gm3": round(self.peak_gm3, 3),
            "dry": self.dry,
            "found_damp": self.found_damp,
        }

    @property
    def added_gm3(self) -> float | None:
        """Return what the laundry adds now."""
        return self.samples[-1][1] if self.samples else None

    @property
    def seems_dry(self) -> bool | None:
        """Return whether the laundry seems dry, or None if the humidity doesn't tell."""
        if self.found_damp:
            return None
        if self.dry:
            return True
        if self.undisturbed_since is None or not self._can_tell:
            return None
        return False

    @property
    def _can_tell(self) -> bool:
        """Return whether the laundry, and not the weather, makes the room more humid."""
        return (
            self.indoor_offset_gm3 is not None and self.peak_gm3 >= MIN_LAUNDRY_HUMIDITY_GM3
        )

    def set_loads(self, session_ids: Collection[str]) -> None:
        """Start over with the loads that hang in the room now."""
        if self.session_ids == set(session_ids):
            return
        if not self.session_ids.issuperset(session_ids):
            self.dry = self.found_damp = False
        self.session_ids = set(session_ids)
        # Other loads make the room humid in another way than the ones until now
        if self.added_gm3 is not None:
            self.peak_gm3 = max(0.0, self.added_gm3)
        self._start_window()

    def update(
        self, now: datetime, room_gm3: float, outdoor_gm3: float | None, disturbed: bool
    ) -> None:
        """Add a reading. disturbed is whether something else takes water out of the room."""
        self._follow_outdoors(now, outdoor_gm3)
        if disturbed or now - self.updated_at > _MAX_GAP:
            self._start_window()
        self.updated_at = now
        if disturbed:
            return
        if self.undisturbed_since is None:
            self.undisturbed_since = now
        self.samples = [sample for sample in self.samples if now - sample[0] <= _WINDOW]
        self.samples.append((now, room_gm3 - self.background_gm3))
        if now - self.undisturbed_since < _WINDOW:
            return
        added = [value for _, value in self.samples]
        # A shower makes the room more humid than laundry does, but not for that long
        self.peak_gm3 = max(self.peak_gm3, min(added))
        half = len(added) // 2
        rise = _mean(added[half:]) - _mean(added[:half]) if half else 0.0
        self.dry = self.dry or (
            self._can_tell
            and max(added) <= self.peak_gm3 * DRY_ROOM_SHARE
            # Once a window is closed, wet laundry makes the room humid again
            and rise <= self.peak_gm3 * _MAX_RISE_SHARE
        )

    def _start_window(self) -> None:
        self.samples = []
        self.undisturbed_since = None

    def _follow_outdoors(self, now: datetime, outdoor_gm3: float | None) -> None:
        """Let the background change as the air outdoors does, which takes some hours."""
        if outdoor_gm3 is None:
            return
        if self.indoor_offset_gm3 is None:
            self.indoor_offset_gm3 = self.background_gm3 - outdoor_gm3
        hours = max(0.0, (now - self.updated_at) / timedelta(hours=1))
        target = max(0.0, outdoor_gm3 + self.indoor_offset_gm3)
        share = 1.0 - math.exp(-hours / ROOM_FOLLOWS_OUTDOORS_HOURS)
        self.background_gm3 += (target - self.background_gm3) * share


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)
