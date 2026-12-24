"""Pure-Python rule-based drying advisor for AirDry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .const import (
    ACTION_AC_DRY,
    ACTION_AC_HEAT,
    ACTION_DEHUMIDIFIER_ON,
    ACTION_FAN_ON,
    ACTION_HEATING_OFF,
    ACTION_HEATING_UP,
    ACTION_MANUAL_BOOST_ON,
    ADVICE_AVOID_RAIN,
    ADVICE_BRING_INSIDE_RAIN_NOW,
    ADVICE_BRING_INSIDE_RAIN_SOON,
    ADVICE_BRING_INSIDE_SUNSET,
    ADVICE_CLOSE_WINDOW_COLD,
    ADVICE_CLOSE_WINDOW_HUMID,
    ADVICE_CLOSE_WINDOW_RAIN,
    ADVICE_COLD_SLOW_DRYING,
    ADVICE_COVERED_RAIN_SLOW,
    ADVICE_FASTER_OUTDOORS,
    ADVICE_GOOD_CONDITIONS,
    ADVICE_HEATING_NEEDS_VENTILATION,
    ADVICE_HEATING_OFF_SCHEDULE,
    ADVICE_MOLD_RISK_HIGH,
    ADVICE_OPEN_WINDOW,
    ADVICE_OPTIMAL_CONDITIONS,
    ADVICE_RAISE_HEATING,
    ADVICE_SECURE_CLOTHES_WIND,
    ADVICE_SLOW_CONDITIONS,
    ADVICE_TURN_OFF_HEATING_WINDOW,
    ADVICE_TURN_ON_AC_DRY,
    ADVICE_TURN_ON_AC_HEAT,
    ADVICE_TURN_ON_DEHUMIDIFIER,
    ADVICE_TURN_ON_FAN,
    ADVICE_VENTILATE_BRIEFLY,
    ADVICE_WINDOW_OPEN_GOOD,
    DEFAULT_MOLD_RH_THRESHOLD,
    DEFAULT_TARGET_AC_HEAT_TEMP,
    DEFAULT_TARGET_HEATING_TEMP,
    DEFAULT_WIND_GUST_THRESHOLD,
    SEVERITY_ACTION,
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_ORDER,
    SEVERITY_WARNING,
    ZONE_TYPE_OUTDOOR_COVERED,
)
from .physics import IndoorConditions, OutdoorConditions, OutdoorSimulationResult, Psychrometrics


@dataclass(frozen=True, slots=True)
class AdviceItem:
    """Single structured drying recommendation."""

    code: str
    severity: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RecommendedAction:
    """Actionable device control suggestion tied to a specific entity."""

    action_type: str
    entity_id: str | None
    reason_code: str
    target_temp: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize for entity attributes and service responses."""
        data: dict[str, Any] = {
            "action_type": self.action_type,
            "entity_id": self.entity_id,
            "reason_code": self.reason_code,
        }
        if self.target_temp is not None:
            data["target_temp"] = self.target_temp
        return data


@dataclass(frozen=True, slots=True)
class AdviceResult:
    """Prioritized advice output for a drying zone."""

    primary_code: str
    items: list[AdviceItem]
    recommended_actions: list[RecommendedAction]
    mold_risk: bool
    rain_risk: bool


def _prioritize(items: list[AdviceItem]) -> list[AdviceItem]:
    """Return items sorted by severity (critical -> warning -> action -> info)."""
    return sorted(items, key=lambda item: SEVERITY_ORDER.get(item.severity, 99))


def evaluate_indoor_advice(
    cond: IndoorConditions,
    room_psy: Psychrometrics,
    outdoor_temp_c: float,
    outdoor_is_raining: bool,
    *,
    has_dehumidifier: bool = False,
    dehumidifier_entity: str | None = None,
    has_ac: bool = False,
    ac_entity: str | None = None,
    ac_can_dry: bool = True,
    ac_can_heat: bool = True,
    has_fan: bool = False,
    fan_entity: str | None = None,
    has_heater: bool = False,
    heater_entity: str | None = None,
    heater_can_heat: bool = True,
    heater_can_turn_off: bool = True,
    has_manual_boost: bool = False,
    manual_boost_entity: str | None = None,
    has_heating_schedule: bool = False,
    heater_target_temp: float | None = None,
    mold_rh_threshold: float = DEFAULT_MOLD_RH_THRESHOLD,
    estimated_hours: float = 0.0,
    best_outdoor_hours: float | None = None,
    best_outdoor_name: str | None = None,
) -> AdviceResult:
    """Evaluate structured advice and device suggestions for an indoor zone."""
    items: list[AdviceItem] = []
    actions: list[RecommendedAction] = []
    delta_ah = room_psy.absolute_humidity_gm3 - cond.outdoor_ah_gm3
    mold_risk = room_psy.rh_pct >= mold_rh_threshold and not cond.dehumidifier_active

    # 1. Window ventilation advice (based on absolute humidity difference)
    if outdoor_is_raining:
        if cond.window_open:
            items.append(AdviceItem(ADVICE_CLOSE_WINDOW_RAIN, SEVERITY_WARNING))
        else:
            items.append(AdviceItem(ADVICE_CLOSE_WINDOW_RAIN, SEVERITY_INFO))
    elif delta_ah >= 1.2:
        params = {
            "outdoor_ah": round(cond.outdoor_ah_gm3, 1),
            "indoor_ah": round(room_psy.absolute_humidity_gm3, 1),
            "outdoor_temp": round(outdoor_temp_c, 1),
        }
        if not cond.window_open:
            if outdoor_temp_c >= 14.0:
                items.append(AdviceItem(ADVICE_OPEN_WINDOW, SEVERITY_ACTION, params))
            else:
                sev = SEVERITY_ACTION if room_psy.rh_pct >= 60.0 else SEVERITY_INFO
                items.append(AdviceItem(ADVICE_VENTILATE_BRIEFLY, sev, params))
        elif outdoor_temp_c < 13.0 and cond.heater_active and cond.heating_schedule_on:
            items.append(AdviceItem(ADVICE_TURN_OFF_HEATING_WINDOW, SEVERITY_WARNING, params))
            if heater_entity and heater_can_turn_off:
                actions.append(
                    RecommendedAction(
                        action_type=ACTION_HEATING_OFF,
                        entity_id=heater_entity,
                        reason_code=ADVICE_TURN_OFF_HEATING_WINDOW,
                    )
                )
        else:
            items.append(AdviceItem(ADVICE_WINDOW_OPEN_GOOD, SEVERITY_INFO, params))
    elif delta_ah <= -0.5:
        params = {
            "outdoor_ah": round(cond.outdoor_ah_gm3, 1),
            "indoor_ah": round(room_psy.absolute_humidity_gm3, 1),
        }
        sev = SEVERITY_ACTION if cond.window_open else SEVERITY_INFO
        items.append(AdviceItem(ADVICE_CLOSE_WINDOW_HUMID, sev, params))
    elif cond.window_open and outdoor_temp_c < 14.0:
        items.append(
            AdviceItem(
                ADVICE_CLOSE_WINDOW_COLD,
                SEVERITY_ACTION,
                {"outdoor_temp": round(outdoor_temp_c, 1)},
            )
        )

    # 2. Mold / condensation warning
    if mold_risk:
        items.append(
            AdviceItem(
                ADVICE_MOLD_RISK_HIGH,
                SEVERITY_WARNING,
                {"humidity": round(room_psy.rh_pct)},
            )
        )

    # 3. Equipment suggestions ordered by energy efficiency:
    # dehumidifier > circulation fan > AC (dry only when T >= 21 °C)
    if has_dehumidifier and not cond.dehumidifier_active and room_psy.rh_pct >= 55.0:
        items.append(
            AdviceItem(
                ADVICE_TURN_ON_DEHUMIDIFIER,
                SEVERITY_ACTION,
                {"humidity": round(room_psy.rh_pct)},
            )
        )
        if dehumidifier_entity:
            actions.append(
                RecommendedAction(
                    action_type=ACTION_DEHUMIDIFIER_ON,
                    entity_id=dehumidifier_entity,
                    reason_code=ADVICE_TURN_ON_DEHUMIDIFIER,
                )
            )

    if has_fan and not cond.fan_active and room_psy.wet_bulb_depression_c < 8.5:
        items.append(
            AdviceItem(
                ADVICE_TURN_ON_FAN,
                SEVERITY_ACTION,
                {"wbd": round(room_psy.wet_bulb_depression_c, 1)},
            )
        )
        if fan_entity:
            actions.append(
                RecommendedAction(
                    action_type=ACTION_FAN_ON,
                    entity_id=fan_entity,
                    reason_code=ADVICE_TURN_ON_FAN,
                )
            )

    if has_ac and (ac_can_dry or ac_can_heat) and cond.ac_mode == "off":
        if ac_can_dry and room_psy.temp_c >= 21.0 and room_psy.rh_pct >= 60.0:
            items.append(
                AdviceItem(
                    ADVICE_TURN_ON_AC_DRY,
                    SEVERITY_ACTION,
                    {"humidity": round(room_psy.rh_pct)},
                )
            )
            if ac_entity:
                actions.append(
                    RecommendedAction(
                        action_type=ACTION_AC_DRY,
                        entity_id=ac_entity,
                        reason_code=ADVICE_TURN_ON_AC_DRY,
                    )
                )
        elif (
            ac_can_heat
            and room_psy.temp_c < 20.0
            and not (has_heating_schedule and cond.heating_schedule_on)
        ):
            items.append(
                AdviceItem(
                    ADVICE_TURN_ON_AC_HEAT,
                    SEVERITY_ACTION,
                    {"temp": round(room_psy.temp_c, 1)},
                )
            )
            if ac_entity:
                actions.append(
                    RecommendedAction(
                        action_type=ACTION_AC_HEAT,
                        entity_id=ac_entity,
                        reason_code=ADVICE_TURN_ON_AC_HEAT,
                        target_temp=DEFAULT_TARGET_AC_HEAT_TEMP,
                    )
                )
    elif has_manual_boost and not cond.manual_boost_active:
        boost_code: str | None = None
        if room_psy.temp_c >= 21.0 and room_psy.rh_pct >= 60.0:
            boost_code = ADVICE_TURN_ON_AC_DRY
        elif room_psy.temp_c < 19.0 and not (has_heating_schedule and cond.heating_schedule_on):
            boost_code = ADVICE_TURN_ON_AC_HEAT
        elif room_psy.wet_bulb_depression_c < 7.5:
            boost_code = ADVICE_TURN_ON_FAN

        if boost_code is not None:
            items.append(
                AdviceItem(
                    boost_code,
                    SEVERITY_ACTION,
                    {"wbd": round(room_psy.wet_bulb_depression_c, 1)},
                )
            )
            actions.append(
                RecommendedAction(
                    action_type=ACTION_MANUAL_BOOST_ON,
                    entity_id=manual_boost_entity,
                    reason_code=boost_code,
                )
            )

    # 4. Radiator / heating advice (avoid trapping moisture without extraction)
    if has_heater and room_psy.temp_c < 22.0 and outdoor_temp_c < 18.0:
        if cond.heating_schedule_on:
            if not cond.window_open and room_psy.rh_pct >= 65.0 and not cond.dehumidifier_active:
                if cond.heater_active:
                    items.append(
                        AdviceItem(
                            ADVICE_HEATING_NEEDS_VENTILATION,
                            SEVERITY_WARNING,
                            {"humidity": round(room_psy.rh_pct)},
                        )
                    )
            elif not cond.window_open and (
                not cond.heater_active
                or (heater_target_temp is not None and heater_target_temp < 21.5)
            ):
                items.append(
                    AdviceItem(
                        ADVICE_RAISE_HEATING,
                        SEVERITY_ACTION,
                        {"target_temp": DEFAULT_TARGET_HEATING_TEMP},
                    )
                )
                if heater_entity and heater_can_heat:
                    actions.append(
                        RecommendedAction(
                            action_type=ACTION_HEATING_UP,
                            entity_id=heater_entity,
                            reason_code=ADVICE_RAISE_HEATING,
                            target_temp=DEFAULT_TARGET_HEATING_TEMP,
                        )
                    )
        elif room_psy.temp_c < 20.0:
            items.append(AdviceItem(ADVICE_HEATING_OFF_SCHEDULE, SEVERITY_INFO))

    # 5. Faster outdoor alternative
    if (
        best_outdoor_hours is not None
        and best_outdoor_name
        and estimated_hours > 0
        and best_outdoor_hours < estimated_hours * 0.65
        and best_outdoor_hours <= 6.0
    ):
        items.append(
            AdviceItem(
                ADVICE_FASTER_OUTDOORS,
                SEVERITY_INFO,
                {"zone": best_outdoor_name, "hours": round(best_outdoor_hours, 1)},
            )
        )

    # 6. General indoor quality baseline if no urgent items
    if not items:
        if room_psy.wet_bulb_depression_c >= 7.0:
            items.append(AdviceItem(ADVICE_OPTIMAL_CONDITIONS, SEVERITY_INFO))
        elif room_psy.wet_bulb_depression_c >= 3.5:
            items.append(AdviceItem(ADVICE_GOOD_CONDITIONS, SEVERITY_INFO))
        else:
            items.append(AdviceItem(ADVICE_SLOW_CONDITIONS, SEVERITY_INFO))

    ordered = _prioritize(items)
    return AdviceResult(
        primary_code=ordered[0].code,
        items=ordered,
        recommended_actions=actions,
        mold_risk=mold_risk,
        rain_risk=False,
    )


def evaluate_outdoor_advice(
    cond: OutdoorConditions,
    psy: Psychrometrics,
    sim: OutdoorSimulationResult,
    *,
    zone_type: str,
    wind_gust_threshold_kmh: float = DEFAULT_WIND_GUST_THRESHOLD,
    finishes_after_sunset: bool = False,
    has_load: bool = True,
) -> AdviceResult:
    """Evaluate structured advice for an outdoor or covered-outdoor zone.

    Without a load there is nothing to bring inside, so the advice is about
    whether to hang one.
    """
    items: list[AdviceItem] = []
    is_covered = zone_type == ZONE_TYPE_OUTDOOR_COVERED
    rain_soon = not cond.is_raining and sim.rain_expected
    rain_risk = (cond.is_raining or rain_soon) and not is_covered

    if cond.is_raining:
        if is_covered:
            items.append(AdviceItem(ADVICE_COVERED_RAIN_SLOW, SEVERITY_WARNING))
        elif not has_load:
            items.append(AdviceItem(ADVICE_AVOID_RAIN, SEVERITY_WARNING))
        else:
            items.append(AdviceItem(ADVICE_BRING_INSIDE_RAIN_NOW, SEVERITY_CRITICAL))
    elif rain_soon:
        rain_params = {
            "in_hours": sim.first_rain_in_hours,
            "probability": sim.first_rain_prob,
            "rain_at": sim.first_rain_at.isoformat() if sim.first_rain_at else None,
        }
        if is_covered:
            items.append(AdviceItem(ADVICE_COVERED_RAIN_SLOW, SEVERITY_INFO, rain_params))
        elif not has_load:
            items.append(AdviceItem(ADVICE_AVOID_RAIN, SEVERITY_WARNING, rain_params))
        else:
            items.append(AdviceItem(ADVICE_BRING_INSIDE_RAIN_SOON, SEVERITY_WARNING, rain_params))

    if sim.max_wind_gust_kmh >= wind_gust_threshold_kmh:
        items.append(
            AdviceItem(
                ADVICE_SECURE_CLOTHES_WIND,
                SEVERITY_WARNING,
                {"max_gust_kmh": round(sim.max_wind_gust_kmh)},
            )
        )

    if has_load and (finishes_after_sunset or sim.hours > 12.0):
        items.append(
            AdviceItem(
                ADVICE_BRING_INSIDE_SUNSET,
                SEVERITY_INFO,
                {"hours": round(sim.hours, 1)},
            )
        )

    if cond.temp_c < 6.0:
        items.append(
            AdviceItem(
                ADVICE_COLD_SLOW_DRYING,
                SEVERITY_INFO,
                {"temp": round(cond.temp_c, 1)},
            )
        )
    elif psy.wet_bulb_depression_c >= 7.0:
        items.append(
            AdviceItem(
                ADVICE_OPTIMAL_CONDITIONS,
                SEVERITY_INFO,
                {"wbd": round(psy.wet_bulb_depression_c, 1)},
            )
        )
    elif psy.wet_bulb_depression_c >= 3.0:
        items.append(
            AdviceItem(
                ADVICE_GOOD_CONDITIONS,
                SEVERITY_INFO,
                {"wbd": round(psy.wet_bulb_depression_c, 1), "wind_kmh": round(cond.wind_kmh)},
            )
        )
    else:
        items.append(
            AdviceItem(
                ADVICE_SLOW_CONDITIONS,
                SEVERITY_INFO,
                {"wbd": round(psy.wet_bulb_depression_c, 1)},
            )
        )

    ordered = _prioritize(items)
    return AdviceResult(
        primary_code=ordered[0].code,
        items=ordered,
        recommended_actions=[],
        mold_risk=False,
        rain_risk=rain_risk,
    )
