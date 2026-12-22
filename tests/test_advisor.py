"""Unit tests for the pure-Python AirDry rule-based advisor."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from tests._loader import load_airdry_modules

const, physics, advisor = load_airdry_modules()


class TestIndoorAdvisor(unittest.TestCase):
    """Validate indoor recommendation rules and priority ordering."""

    def test_open_window_when_outdoor_drier_and_mild(self) -> None:
        cond = physics.IndoorConditions(
            temp_c=21.0, rh_pct=65.0, outdoor_ah_gm3=6.0, window_open=False
        )
        psy = physics.compute_psychrometrics(cond.temp_c, cond.rh_pct)
        res = advisor.evaluate_indoor_advice(
            cond, psy, outdoor_temp_c=16.0, outdoor_is_raining=False
        )
        codes = [item.code for item in res.items]
        self.assertIn(const.ADVICE_OPEN_WINDOW, codes)

    def test_window_open_with_cold_outdoor_and_heating_warns(self) -> None:
        cond = physics.IndoorConditions(
            temp_c=19.0,
            rh_pct=55.0,
            outdoor_ah_gm3=5.0,
            window_open=True,
            heater_active=True,
            heating_schedule_on=True,
        )
        psy = physics.compute_psychrometrics(cond.temp_c, cond.rh_pct)
        res = advisor.evaluate_indoor_advice(
            cond,
            psy,
            outdoor_temp_c=9.0,
            outdoor_is_raining=False,
            has_heater=True,
            heater_entity="climate.radiator",
        )
        self.assertEqual(res.primary_code, const.ADVICE_TURN_OFF_HEATING_WINDOW)
        self.assertEqual(res.recommended_actions[0].action_type, const.ACTION_HEATING_OFF)

    def test_high_humidity_triggers_mold_risk_and_dehumidifier_action(self) -> None:
        cond = physics.IndoorConditions(
            temp_c=19.0, rh_pct=74.0, outdoor_ah_gm3=13.0, window_open=True
        )
        psy = physics.compute_psychrometrics(cond.temp_c, cond.rh_pct)
        res = advisor.evaluate_indoor_advice(
            cond,
            psy,
            outdoor_temp_c=16.0,
            outdoor_is_raining=False,
            has_dehumidifier=True,
            dehumidifier_entity="humidifier.laundry",
        )
        self.assertTrue(res.mold_risk)
        self.assertEqual(res.primary_code, const.ADVICE_MOLD_RISK_HIGH)
        codes = [item.code for item in res.items]
        self.assertIn(const.ADVICE_CLOSE_WINDOW_HUMID, codes)
        self.assertIn(const.ADVICE_TURN_ON_DEHUMIDIFIER, codes)
        self.assertEqual(res.recommended_actions[0].action_type, const.ACTION_DEHUMIDIFIER_ON)

    def test_manual_boost_and_heater_suggestions(self) -> None:
        cond = physics.IndoorConditions(
            temp_c=20.0,
            rh_pct=63.0,
            outdoor_ah_gm3=9.0,
            window_open=False,
            heater_active=False,
            heating_schedule_on=True,
        )
        psy = physics.compute_psychrometrics(cond.temp_c, cond.rh_pct)
        res = advisor.evaluate_indoor_advice(
            cond,
            psy,
            outdoor_temp_c=12.0,
            outdoor_is_raining=False,
            has_manual_boost=True,
            has_heater=True,
            heater_entity="climate.radiator",
            heater_target_temp=17.0,
        )
        codes = [item.code for item in res.items]
        self.assertIn(const.ADVICE_TURN_ON_AC_DRY, codes)
        self.assertIn(const.ADVICE_RAISE_HEATING, codes)
        self.assertTrue(
            any(a.action_type == const.ACTION_HEATING_UP for a in res.recommended_actions)
        )


class TestOutdoorAdvisor(unittest.TestCase):
    """Validate outdoor advice priorities for rain, gusts, and sunset."""

    def test_raining_now_is_critical_on_open_air(self) -> None:
        cond = physics.OutdoorConditions(temp_c=15.0, rh_pct=90.0, is_raining=True)
        psy = physics.compute_psychrometrics(15.0, 90.0)
        sim = physics.OutdoorSimulationResult(
            hours=12.0,
            completed=True,
            exceeds_48h=False,
            first_rain_in_hours=0,
            first_rain_at=datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
            first_rain_prob=100,
            max_wind_gust_kmh=40.0,
            current_rate_pct_h=0.0,
        )
        res = advisor.evaluate_outdoor_advice(cond, psy, sim, zone_type=const.ZONE_TYPE_OUTDOOR)
        self.assertTrue(res.rain_risk)
        self.assertEqual(res.primary_code, const.ADVICE_BRING_INSIDE_RAIN_NOW)

    def test_covered_zone_has_no_rain_risk_flag(self) -> None:
        cond = physics.OutdoorConditions(temp_c=15.0, rh_pct=82.0, is_raining=True)
        psy = physics.compute_psychrometrics(15.0, 82.0)
        sim = physics.OutdoorSimulationResult(
            hours=10.0,
            completed=True,
            exceeds_48h=False,
            first_rain_in_hours=0,
            first_rain_at=datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
            first_rain_prob=100,
            max_wind_gust_kmh=20.0,
            current_rate_pct_h=2.0,
        )
        res = advisor.evaluate_outdoor_advice(
            cond, psy, sim, zone_type=const.ZONE_TYPE_OUTDOOR_COVERED
        )
        self.assertFalse(res.rain_risk)
        self.assertEqual(res.primary_code, const.ADVICE_COVERED_RAIN_SLOW)

    def test_strong_gusts_warn_when_dry(self) -> None:
        cond = physics.OutdoorConditions(temp_c=18.0, rh_pct=45.0, wind_kmh=20.0, wind_gust_kmh=38.0)
        psy = physics.compute_psychrometrics(18.0, 45.0)
        sim = physics.OutdoorSimulationResult(
            hours=3.5,
            completed=True,
            exceeds_48h=False,
            first_rain_in_hours=None,
            first_rain_at=None,
            first_rain_prob=0,
            max_wind_gust_kmh=41.0,
            current_rate_pct_h=28.0,
        )
        res = advisor.evaluate_outdoor_advice(
            cond, psy, sim, zone_type=const.ZONE_TYPE_OUTDOOR, wind_gust_threshold_kmh=35.0
        )
        self.assertFalse(res.rain_risk)
        self.assertEqual(res.primary_code, const.ADVICE_SECURE_CLOTHES_WIND)


if __name__ == "__main__":
    unittest.main()
