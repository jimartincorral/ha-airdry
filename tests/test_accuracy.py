"""Unit tests for how right the estimates of finished loads were."""

from __future__ import annotations

from typing import Any

import pytest

from tests._loader import load_airdry_modules

const, accuracy = load_airdry_modules("const", "accuracy")


def _load(
    estimated: float | None, elapsed: float, feedback: str, damp: float | None = None, **values: Any
) -> dict[str, Any]:
    return {
        "zone_id": "terrace",
        "estimated_hours": estimated,
        "elapsed_hours": elapsed,
        "found_damp_hours": damp,
        "feedback": feedback,
        "moved": False,
        **values,
    }


@pytest.mark.parametrize(
    ("load", "error"),
    [
        # Dry when expected, and collected right then or much later
        (_load(10.0, 10.1, "just_right"), 0.0),
        (_load(10.0, 30.0, "just_right"), 0.0),
        # Dry before it should have been
        (_load(10.0, 6.0, "already_dry"), 4.0),
        (_load(10.0, 6.0, "just_right"), 4.0),
        # Damp when it should have been dry, so it needed more than that
        (_load(10.0, 24.0, "just_right", damp=20.0), -13.0),
        (_load(10.0, 21.0, "just_right", damp=20.0), -11.0),
        (_load(10.0, 20.0, "still_damp"), -13.0),
        (_load(10.0, 25.0, "none", damp=20.0), -13.0),
        # Damp while it should have been damp, then dry when expected
        (_load(10.0, 10.5, "just_right", damp=5.0), 0.0),
    ],
)
def test_error(load: dict[str, Any], error: float) -> None:
    assert accuracy.estimate_error_hours(load) == pytest.approx(error)


@pytest.mark.parametrize(
    "load",
    [
        _load(10.0, 12.0, "none"),
        _load(10.0, 6.0, "still_damp"),
        _load(10.0, 12.0, "none", damp=5.0),
        _load(10.0, 0.2, "already_dry"),
        _load(None, 12.0, "just_right"),
        _load(10.0, 6.0, "already_dry", moved=True),
    ],
)
def test_unknown_error(load: dict[str, Any]) -> None:
    assert accuracy.estimate_error_hours(load) is None
    assert accuracy.zone_accuracy([load], "terrace") is None


def test_zone_accuracy() -> None:
    result = accuracy.zone_accuracy(
        [
            _load(10.0, 11.0, "just_right"),  # 100%
            _load(10.0, 12.0, "none"),
            _load(10.0, 20.0, "just_right", damp=20.0),  # 50%
            _load(10.0, 7.5, "already_dry"),  # 75%
            _load(10.0, 9.5, "already_dry"),  # 95% is close enough
            _load(10.0, 1.0, "already_dry", zone_id="laundry"),
        ],
        "terrace",
    )
    assert result.as_dict() == {
        "accuracy_pct": 80,
        "loads": 4,
        "too_short": 1,
        "too_long": 1,
        "average_error_hours": pytest.approx(-1.8, abs=0.05),
    }


def test_only_the_latest_loads_count() -> None:
    right = [_load(10.0, 10.0, "just_right")] * const.ACCURACY_LOADS
    old = [_load(10.0, 20.0, "still_damp")] * 5
    assert accuracy.zone_accuracy(right + old, "terrace").accuracy_pct == 100
    assert accuracy.zone_accuracy(old + right, "terrace").accuracy_pct < 80
