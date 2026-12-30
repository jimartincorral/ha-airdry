"""Compare estimates of finished loads with how dry the loads turned out to be."""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from statistics import fmean
from typing import Any

from .const import (
    ACCURACY_LOADS,
    FEEDBACK_ALREADY_DRY,
    FEEDBACK_JUST_RIGHT,
    FEEDBACK_STILL_DAMP,
    MIN_FEEDBACK_HOURS,
    STILL_DAMP_NEED,
)

_CLOSE_ENOUGH = 0.9  # Estimates at least this close aren't too short or too long


@dataclass(frozen=True, slots=True)
class Accuracy:
    """How right the latest estimates of a zone were."""

    accuracy_pct: int
    loads: int
    too_short: int
    too_long: int
    average_error_hours: float  # Negative if the estimates are too short

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_error_hours(load: Mapping[str, Any]) -> float | None:
    """Return how far off a load's first estimate was, negative if it was too short.

    Nobody sees when a load gets dry, only whether it is when they check it. So the
    estimate is right if it's between the last time the load was found damp, plus the
    drying it still needed then, and the time it was found dry. None if that's unknown.
    """
    estimate = load.get("estimated_hours")
    elapsed = load["elapsed_hours"]
    if not estimate or elapsed < MIN_FEEDBACK_HOURS or load["moved"]:
        return None
    feedback = load["feedback"]
    dry_hours = elapsed if feedback in (FEEDBACK_JUST_RIGHT, FEEDBACK_ALREADY_DRY) else None
    damp_hours = elapsed if feedback == FEEDBACK_STILL_DAMP else load["found_damp_hours"]
    if damp_hours is not None:
        earliest = damp_hours * STILL_DAMP_NEED
        if dry_hours is not None:
            earliest = min(earliest, dry_hours)
        if estimate < earliest:
            return estimate - earliest
    if dry_hours is None:
        return None
    return max(0.0, estimate - dry_hours)


def zone_accuracy(newest_first: Iterable[Mapping[str, Any]], zone_id: str) -> Accuracy | None:
    """Return how right the estimates for the latest loads in a zone were."""
    known = (
        (load["estimated_hours"], error)
        for load in newest_first
        if load["zone_id"] == zone_id and (error := estimate_error_hours(load)) is not None
    )
    latest = [
        (error, min(estimate, estimate - error) / max(estimate, estimate - error))
        for estimate, error in itertools.islice(known, ACCURACY_LOADS)
    ]
    if not latest:
        return None
    return Accuracy(
        accuracy_pct=round(100 * fmean(closeness for _, closeness in latest)),
        loads=len(latest),
        too_short=sum(error < 0 and closeness < _CLOSE_ENOUGH for error, closeness in latest),
        too_long=sum(error > 0 and closeness < _CLOSE_ENOUGH for error, closeness in latest),
        average_error_hours=round(fmean(error for error, _ in latest), 1),
    )
