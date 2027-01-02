"""Unit tests for noticing from a room's humidity that the laundry in it is dry."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from tests._loader import load_airdry_modules

const, dryness = load_airdry_modules("const", "dryness")

START = datetime(2026, 1, 15, 8, tzinfo=UTC)
DRY_AFTER = 20.0
OUTDOORS = 6.0
BACKGROUND = 8.0


def _added(hours: float, most: float = 3.0) -> float:
    """Return the humidity from laundry that gets dry after 20 hours."""
    if hours < DRY_AFTER * 0.6:
        return most * (1 - math.exp(-hours / 2))
    return most / (1 + math.exp((hours - DRY_AFTER * 0.85) / 1.2))


def _watch(loads: set[str] | None = None) -> dryness.HumidityWatch:
    return dryness.HumidityWatch(loads or {"a"}, BACKGROUND, START)


def _follow(
    watch: dryness.HumidityWatch,
    until: float,
    *,
    start: float = 0.0,
    added: Callable[[float], float] = _added,
    outdoors: Callable[[float], float | None] = lambda _: OUTDOORS,
    background: Callable[[float], float] = lambda _: BACKGROUND,
    disturbed: Callable[[float], bool] = lambda _: False,
) -> float | None:
    """Update a watch every 10 minutes, and return after how many hours it seemed dry."""
    for step in range(round(start * 6), round(until * 6) + 1):
        hours = step / 6
        was_dry = watch.dry
        watch.update(
            START + timedelta(hours=hours),
            background(hours) + added(hours),
            outdoors(hours),
            disturbed(hours),
        )
        if watch.dry and not was_dry:
            return hours
    return None


def test_laundry_gets_dry() -> None:
    watch = _watch()
    assert watch.seems_dry is None
    # It isn't clear yet that the laundry makes the room humid
    assert _follow(watch, 1) is None
    assert watch.seems_dry is None
    assert _follow(watch, 10, start=1) is None
    assert watch.seems_dry is False
    assert watch.added_gm3 == pytest.approx(3.0, abs=0.1)
    hours = _follow(watch, 40, start=10)
    assert DRY_AFTER <= hours <= DRY_AFTER + 4
    assert watch.seems_dry is True


def test_weather_changes() -> None:
    """Drier air outdoors makes the room drier too, but not the laundry."""

    def _outdoors(hours: float) -> float:
        return OUTDOORS - 3 / (1 + math.exp(8 - hours))

    def _background(hours: float) -> float:
        return _outdoors(hours - 3) + 2

    watch = _watch()
    hours = _follow(watch, 40, outdoors=_outdoors, background=_background)
    assert DRY_AFTER - 1 <= hours <= DRY_AFTER + 5


def test_unknown_weather() -> None:
    watch = _watch()
    assert _follow(watch, 40, outdoors=lambda _: None) is None
    assert watch.seems_dry is None


def test_rooms_that_cannot_tell() -> None:
    """A big or airy room doesn't get humid."""
    watch = _watch()
    assert _follow(watch, 40, added=lambda hours: _added(hours, most=0.8)) is None
    assert watch.seems_dry is None


def test_shower() -> None:
    """A room that is very humid for a while must not hide what the laundry does."""
    watch = _watch()

    def _with_shower(hours: float) -> float:
        return _added(hours) + (9 if 5 <= hours < 7 else 0)

    hours = _follow(watch, 40, added=_with_shower)
    assert watch.peak_gm3 == pytest.approx(3.0, abs=0.1)
    assert DRY_AFTER <= hours <= DRY_AFTER + 4


@pytest.mark.parametrize("known", [True, False])
def test_open_window(known: bool) -> None:
    """Airing the room takes the humidity out, and wet laundry brings it back."""
    opened = 8.0
    # Without a sensor at the window, only short airing is no problem
    closed = opened + (6.0 if known else 1.0)

    def _aired(hours: float) -> float:
        if opened <= hours < closed:
            return 0.1
        recovered = 1 - math.exp(-(hours - closed) / 6) if hours >= closed else 1.0
        return _added(hours) * recovered

    watch = _watch()
    hours = _follow(
        watch, 40, added=_aired, disturbed=lambda hours: known and opened <= hours < closed
    )
    # The room is still getting humid again when the laundry is nearly dry
    assert DRY_AFTER - 3 <= hours <= DRY_AFTER + 4


def test_device_that_removes_water() -> None:
    watch = _watch()
    _follow(watch, 8)
    assert watch.seems_dry is False
    _follow(watch, 9, start=8, disturbed=lambda _: True)
    assert watch.seems_dry is None


def test_missing_readings() -> None:
    """What happened while the sensors were away isn't known."""
    watch = _watch()
    _follow(watch, 12)
    later = DRY_AFTER + 10
    watch.update(START + timedelta(hours=later), BACKGROUND, OUTDOORS, False)
    assert not watch.dry
    assert _follow(watch, later + 10, start=later) == pytest.approx(later + 3, abs=0.2)


def test_another_load() -> None:
    """A new wet load starts over, also if the others seemed dry."""
    watch = _watch({"a"})
    assert _follow(watch, 40)
    watch.set_loads({"a"})
    assert watch.seems_dry is True
    watch.set_loads({"a", "b"})
    assert watch.seems_dry is None

    added = lambda hours: _added(hours - 40)  # noqa: E731
    assert _follow(watch, 50, start=40, added=added) is None
    assert watch.seems_dry is False
    hours = _follow(watch, 80, start=50, added=added)
    assert DRY_AFTER <= hours - 40 <= DRY_AFTER + 4

    # Taking one down changes nothing
    watch.set_loads({"b"})
    assert watch.seems_dry is True


def test_dry_load_taken_down_next_to_a_damp_one() -> None:
    """One load makes the room less humid than two, without being any drier."""
    watch = _watch({"light", "heavy"})
    _follow(watch, 8, added=lambda hours: _added(hours, most=5.0))
    added = lambda hours: 1.4 if hours < 30 else 1.4 * math.exp(30 - hours)  # noqa: E731
    _follow(watch, 12, start=8, added=added)
    watch.set_loads({"heavy"})
    hours = _follow(watch, 60, start=12, added=added)
    assert 30 <= hours <= 36


def test_found_damp() -> None:
    watch = _watch()
    _follow(watch, 40)
    watch.found_damp = True
    assert watch.seems_dry is None
    _follow(watch, 50, start=40)
    assert watch.seems_dry is None
    watch.set_loads({"b"})
    _follow(watch, 60, start=50, added=lambda hours: _added(hours - 50))
    assert watch.seems_dry is False


def test_restart() -> None:
    """What was learned about the room survives, and only the last hours are needed again."""
    watch = _watch()
    _follow(watch, 12)
    restored = dryness.HumidityWatch.from_dict(watch.as_dict())
    assert restored.as_dict() == watch.as_dict()
    assert restored.seems_dry is None
    hours = _follow(restored, 40, start=12)
    assert DRY_AFTER <= hours <= DRY_AFTER + 4
