"""Unit tests for the pure-Python AirDry physics model."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from tests._loader import load_airdry_modules

const, physics, _ = load_airdry_modules()


class TestPsychrometrics(unittest.TestCase):
    """Validate Magnus-Tetens calculations on real-world conditions."""

    def test_madrid_winter_morning(self) -> None:
        ext = physics.compute_psychrometrics(10.7, 60.0)
        indoor = physics.compute_psychrometrics(20.6, 58.0)

        self.assertAlmostEqual(ext.vpd_kpa, 0.52, places=1)
        self.assertAlmostEqual(ext.absolute_humidity_gm3, 5.9, places=0)
        self.assertAlmostEqual(indoor.vpd_kpa, 1.02, places=1)
        self.assertAlmostEqual(indoor.absolute_humidity_gm3, 10.4, places=0)
        self.assertGreater(indoor.absolute_humidity_gm3, ext.absolute_humidity_gm3)

    def test_humidity_is_clamped(self) -> None:
        low = physics.compute_psychrometrics(20.0, 0.0)
        high = physics.compute_psychrometrics(20.0, 140.0)
        self.assertEqual(low.rh_pct, 1.0)
        self.assertEqual(high.rh_pct, 100.0)
        self.assertEqual(high.vpd_kpa, 0.0)
        self.assertAlmostEqual(high.dew_point_c, 20.0, places=1)


class TestIndoorRate(unittest.TestCase):
    """Validate indoor drying rate multipliers."""

    def test_drier_outdoor_window_beats_closed(self) -> None:
        closed = physics.IndoorConditions(
            temp_c=20.0, rh_pct=55.0, outdoor_ah_gm3=5.5, window_open=False
        )
        opened = physics.IndoorConditions(
            temp_c=20.0, rh_pct=55.0, outdoor_ah_gm3=5.5, window_open=True
        )
        self.assertGreater(physics.compute_indoor_rate(opened), physics.compute_indoor_rate(closed))

    def test_ac_dry_and_dehumidifier_accelerate(self) -> None:
        base = physics.IndoorConditions(temp_c=20.0, rh_pct=65.0, outdoor_ah_gm3=8.0)
        ac_dry = physics.IndoorConditions(
            temp_c=20.0, rh_pct=65.0, outdoor_ah_gm3=8.0, ac_mode="dry"
        )
        dehum = physics.IndoorConditions(
            temp_c=20.0, rh_pct=65.0, outdoor_ah_gm3=8.0, dehumidifier_active=True
        )
        self.assertGreater(physics.compute_indoor_rate(ac_dry), physics.compute_indoor_rate(base))
        self.assertGreater(physics.compute_indoor_rate(dehum), physics.compute_indoor_rate(ac_dry))

    def test_calibration_factor_scales_rate_and_clamps(self) -> None:
        cond = physics.IndoorConditions(temp_c=20.0, rh_pct=55.0, outdoor_ah_gm3=6.0)
        base = physics.compute_indoor_rate(cond, calibration_factor=1.0)
        faster = physics.compute_indoor_rate(cond, calibration_factor=1.5)
        clamped_high = physics.compute_indoor_rate(cond, calibration_factor=5.0)
        self.assertAlmostEqual(faster, base * 1.5, places=4)
        self.assertAlmostEqual(clamped_high, base * const.MAX_CALIBRATION_FACTOR, places=4)


class TestOutdoorSimulation(unittest.TestCase):
    """Validate outdoor drying rates and 48-hour forecast simulation."""

    def test_rain_stops_open_air_but_allows_slow_covered(self) -> None:
        r_open = physics.compute_outdoor_rate(
            temp_c=16.0,
            rh_pct=82.0,
            wind_kmh=12.0,
            uv_index=1.0,
            is_raining=True,
            zone_type=const.ZONE_TYPE_OUTDOOR,
        )
        r_cov = physics.compute_outdoor_rate(
            temp_c=16.0,
            rh_pct=82.0,
            wind_kmh=12.0,
            uv_index=1.0,
            is_raining=True,
            zone_type=const.ZONE_TYPE_OUTDOOR_COVERED,
        )
        self.assertEqual(r_open, 0.0)
        self.assertGreater(r_cov, 0.0)

    def test_wind_and_sun_exposure_affect_rate(self) -> None:
        exposed_sun = physics.compute_outdoor_rate(
            temp_c=22.0,
            rh_pct=45.0,
            wind_kmh=15.0,
            uv_index=5.0,
            is_raining=False,
            wind_exposure=const.WIND_EXPOSED,
            sun_exposure=const.SUN_FULL,
        )
        sheltered_shade = physics.compute_outdoor_rate(
            temp_c=22.0,
            rh_pct=45.0,
            wind_kmh=15.0,
            uv_index=5.0,
            is_raining=False,
            wind_exposure=const.WIND_SHELTERED,
            sun_exposure=const.SUN_SHADE,
        )
        self.assertGreater(exposed_sun, sheltered_shade)

    def test_simulation_detects_rain_and_gusts(self) -> None:
        now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
        forecast = [
            physics.HourlyForecastPoint(
                dt=now + timedelta(hours=h),
                temp_c=12.0,
                rh_pct=55.0,
                wind_kmh=18.0,
                wind_gust_kmh=42.0 if h == 1 else 25.0,
                uv_index=1.0,
                condition="rainy" if h == 2 else "partlycloudy",
                precipitation_probability=80.0 if h == 2 else 10.0,
            )
            for h in range(12)
        ]
        current = physics.OutdoorConditions(
            temp_c=11.0, rh_pct=58.0, wind_kmh=16.0, wind_gust_kmh=24.0, uv_index=0.5
        )
        zone = physics.ZoneSpec(zone_id="z1", name="Terrace", zone_type=const.ZONE_TYPE_OUTDOOR)
        sim = physics.simulate_outdoor_drying(
            100.0, current, forecast, zone, rain_prob_threshold=60, now_dt=now
        )
        self.assertTrue(sim.completed)
        self.assertEqual(sim.first_rain_in_hours, 2)
        self.assertEqual(sim.first_rain_prob, 80)
        self.assertEqual(sim.max_wind_gust_kmh, 42.0)

    def test_simulation_without_forecast_falls_back(self) -> None:
        now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
        current = physics.OutdoorConditions(
            temp_c=20.0, rh_pct=45.0, wind_kmh=15.0, wind_gust_kmh=20.0, uv_index=4.0
        )
        zone = physics.ZoneSpec(zone_id="z1", name="Terrace", zone_type=const.ZONE_TYPE_OUTDOOR)
        sim = physics.simulate_outdoor_drying(100.0, current, [], zone, now_dt=now)
        self.assertTrue(sim.completed)
        self.assertGreater(sim.hours, 0.5)
        self.assertLess(sim.hours, 12.0)

    def test_advance_progress_and_rewet(self) -> None:
        p1 = physics.advance_progress(0.0, 20.0, const.LOAD_NORMAL, 30.0)
        self.assertAlmostEqual(p1, 10.0, places=3)
        p_heavy = physics.advance_progress(0.0, 20.0, const.LOAD_HEAVY, 30.0)
        self.assertLess(p_heavy, p1)
        p_wet = physics.advance_progress(10.0, 0.0, const.LOAD_NORMAL, 30.0, is_getting_wet=True)
        self.assertAlmostEqual(p_wet, 4.0, places=3)
        p_cap = physics.advance_progress(99.0, 20.0, const.LOAD_LIGHT, 60.0)
        self.assertEqual(p_cap, 100.0)


if __name__ == "__main__":
    unittest.main()
