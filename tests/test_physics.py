"""Unit tests for the pure-Python AirDry physics model."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from tests._loader import load_airdry_modules

const, physics, _ = load_airdry_modules()


class TestPsychrometrics(unittest.TestCase):
    """Validate Magnus-Tetens and Stull wet-bulb calculations."""

    def test_madrid_winter_morning(self) -> None:
        ext = physics.compute_psychrometrics(10.7, 60.0)
        indoor = physics.compute_psychrometrics(20.6, 58.0)

        self.assertAlmostEqual(ext.vpd_kpa, 0.52, places=1)
        self.assertAlmostEqual(ext.absolute_humidity_gm3, 5.9, places=0)
        self.assertAlmostEqual(indoor.vpd_kpa, 1.02, places=1)
        self.assertAlmostEqual(indoor.absolute_humidity_gm3, 10.4, places=0)
        self.assertGreater(indoor.absolute_humidity_gm3, ext.absolute_humidity_gm3)
        self.assertAlmostEqual(ext.wet_bulb_depression_c, 4.05, delta=0.3)
        self.assertAlmostEqual(indoor.wet_bulb_depression_c, 5.31, delta=0.3)

    def test_summer_hot_dry_wet_bulb_stull(self) -> None:
        summer = physics.compute_psychrometrics(34.0, 25.0)
        # Dry air at 34 °C / 25% RH has wet-bulb ~19.5 °C (WBD ~14.5 °C)
        self.assertAlmostEqual(summer.wet_bulb_c, 19.5, delta=0.8)
        self.assertAlmostEqual(summer.wet_bulb_depression_c, 14.5, delta=0.8)

    def test_humidity_is_clamped_and_saturated_wbd_zero(self) -> None:
        low = physics.compute_psychrometrics(20.0, 0.0)
        high = physics.compute_psychrometrics(20.0, 140.0)
        self.assertEqual(low.rh_pct, 1.0)
        self.assertEqual(high.rh_pct, 100.0)
        self.assertEqual(high.vpd_kpa, 0.0)
        self.assertAlmostEqual(high.dew_point_c, 20.0, places=1)
        self.assertAlmostEqual(high.wet_bulb_depression_c, 0.0, delta=0.2)


class TestTwoPhaseCurve(unittest.TestCase):
    """Validate exact consistency between progress and remaining effective units."""

    def test_round_trip_and_falling_rate_slowdown(self) -> None:
        for pct in (0.0, 25.0, 70.0, 82.0, 95.0, 100.0):
            rem = physics.remaining_effective_units(pct)
            self.assertAlmostEqual(physics.progress_from_remaining_units(rem), pct, places=6)

        first_70_per_pct = (
            physics.TOTAL_EFFECTIVE_UNITS - physics.remaining_effective_units(70.0)
        ) / 70.0
        last_30_per_pct = physics.remaining_effective_units(70.0) / 30.0
        self.assertAlmostEqual(last_30_per_pct / first_70_per_pct, 1.615, delta=0.02)

    def test_advancing_one_hour_reduces_remaining_hours_by_one(self) -> None:
        cond = physics.IndoorConditions(temp_c=20.0, rh_pct=55.0, outdoor_ah_gm3=6.0)
        rate = physics.compute_indoor_rate(cond)
        h_start = physics.hours_at_rate(physics.TOTAL_EFFECTIVE_UNITS, rate)
        p_after = physics.advance_progress(0.0, rate, const.LOAD_FACTORS[const.LOAD_NORMAL], 60.0)
        h_after = physics.hours_at_rate(physics.remaining_effective_units(p_after), rate)
        self.assertAlmostEqual(h_start - h_after, 1.0, places=6)

    def test_last_phase_advances_fewer_pct_points_than_first(self) -> None:
        gain_early = physics.advance_progress(20.0, 15.0, const.LOAD_FACTORS[const.LOAD_NORMAL], 30.0) - 20.0
        gain_late = physics.advance_progress(85.0, 15.0, const.LOAD_FACTORS[const.LOAD_NORMAL], 30.0) - 85.0
        self.assertLess(gain_late, gain_early)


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

    def test_devices_count_for_the_air_they_move(self) -> None:
        """The water they remove shows in the humidity, so it must not count twice."""
        base = physics.IndoorConditions(temp_c=20.0, rh_pct=65.0, outdoor_ah_gm3=8.0)
        rate = physics.compute_indoor_rate(base)
        for change, factor in (
            ({"fan_active": True}, 1.55),
            ({"ac_mode": "dry"}, 1.45),
            ({"ac_mode": "cool"}, 1.45),
            ({"dehumidifier_active": True}, 1.15),
        ):
            with self.subTest(change):
                device_rate = physics.compute_indoor_rate(replace(base, **change))
                self.assertAlmostEqual(device_rate / rate, factor, places=2)

    def test_calibration_factor_scales_rate_and_clamps(self) -> None:
        cond = physics.IndoorConditions(temp_c=20.0, rh_pct=55.0, outdoor_ah_gm3=6.0)
        base = physics.compute_indoor_rate(cond, calibration_factor=1.0)
        faster = physics.compute_indoor_rate(cond, calibration_factor=1.5)
        clamped_high = physics.compute_indoor_rate(cond, calibration_factor=5.0)
        self.assertAlmostEqual(faster, base * 1.5, places=4)
        self.assertAlmostEqual(clamped_high, base * const.MAX_CALIBRATION_FACTOR, places=4)


class TestRoomHumidity(unittest.TestCase):
    """Laundry makes the room humid, which slows it down."""

    now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    room = physics.IndoorConditions(temp_c=20.0, rh_pct=50.0, outdoor_ah_gm3=6.0)

    def _hours(self, cond: object, *loads: object, **values: object) -> float:
        """Return how long the first of the loads takes."""
        loads = loads or (physics.Load(),)
        schedule = physics.build_indoor_schedule_from_conditions(
            cond=cond, calibration_factor=1.0, now_dt=self.now, loads=loads, **values
        )
        units = physics.remaining_effective_units(loads[0].progress_pct) * loads[0].factor
        return physics.estimate_indoor_schedule_hours(units, schedule)

    def test_closed_room_takes_longer_than_its_air_now_suggests(self) -> None:
        constant = physics.hours_at_rate(
            physics.TOTAL_EFFECTIVE_UNITS, physics.compute_indoor_rate(self.room)
        )
        hours = self._hours(self.room)
        self.assertGreater(hours, constant * 1.4)
        self.assertLess(hours, constant * 2.0)
        # A very large room hardly gets more humid
        self.assertAlmostEqual(
            self._hours(replace(self.room, room_size_m2=5000.0)), constant, delta=0.1
        )

    def test_what_makes_it_faster(self) -> None:
        alone = self._hours(self.room)
        for change in (
            {"room_size_m2": 24.0},
            {"window_open": True},
            {"fan_active": True},
            {"dehumidifier_active": True},
            {"ac_mode": "dry"},
        ):
            with self.subTest(change):
                self.assertLess(self._hours(replace(self.room, **change)), alone * 0.85)

        fan = self._hours(replace(self.room, fan_active=True))
        dehumidifier = self._hours(replace(self.room, dehumidifier_active=True))
        ac_dry = self._hours(replace(self.room, ac_mode="dry"))
        self.assertLess(dehumidifier, fan)
        self.assertLess(ac_dry, dehumidifier)

    def test_other_loads(self) -> None:
        normal = physics.Load()
        alone = self._hours(self.room, normal)
        self.assertGreater(self._hours(self.room, normal, normal), alone * 1.3)
        # Loads that are dry already don't add water
        self.assertAlmostEqual(self._hours(self.room, normal, physics.Load(100.0, 1.55)), alone)

    def test_bigger_loads_make_the_room_more_humid(self) -> None:
        hours = [
            self._hours(self.room, physics.Load(size=const.LOAD_SIZE_FACTORS[size]))
            for size in const.LOAD_SIZES
        ]
        self.assertEqual(hours, sorted(hours))
        self.assertEqual(hours[1], self._hours(self.room))
        self.assertGreater(hours[2], hours[0] * 1.3)
        # Two small loads are as much laundry as a medium one
        small = physics.Load(size=0.5)
        self.assertAlmostEqual(self._hours(self.room, small, small), hours[1])

    def test_length_of_the_slots_does_not_matter(self) -> None:
        """Not even in a tiny room, whose humidity changes quickly."""

        def _slots(minutes: int) -> list[tuple[datetime, float, float, bool]]:
            return [
                (self.now + timedelta(minutes=start), minutes / 60.0, 0.0, False)
                for start in range(0, 72 * 60, minutes)
            ]

        loads = [physics.Load()] * 2
        for change in ({}, {"window_open": True}, {"dehumidifier_active": True, "ac_mode": "dry"}):
            with self.subTest(change):
                room = replace(self.room, room_size_m2=4.0, **change)
                hourly = self._hours(room, *loads, template_schedule=_slots(60))
                exact = self._hours(room, *loads, template_schedule=_slots(5))
                self.assertAlmostEqual(hourly / exact, 1.0, delta=0.03)

    def test_humidity_goes_back_after_drying(self) -> None:
        humid = replace(self.room, rh_pct=70.0, background_ah_gm3=8.6)
        schedule = physics.build_indoor_schedule_from_conditions(
            cond=humid, calibration_factor=1.0, now_dt=self.now
        )
        self.assertAlmostEqual(
            schedule[-1][2], physics.compute_indoor_rate(self.room), delta=0.1
        )


class TestOutdoorSimulation(unittest.TestCase):
    """Validate outdoor drying rates and 48-hour forecast simulation."""

    def test_rain_stops_open_air_but_allows_slow_covered(self) -> None:
        r_open = physics.compute_outdoor_rate(
            temp_c=16.0,
            rh_pct=82.0,
            wind_kmh=12.0,
            sun=0.129,
            is_raining=True,
            zone_type=const.ZONE_TYPE_OUTDOOR,
        )
        r_cov = physics.compute_outdoor_rate(
            temp_c=16.0,
            rh_pct=82.0,
            wind_kmh=12.0,
            sun=0.129,
            is_raining=True,
            zone_type=const.ZONE_TYPE_OUTDOOR_COVERED,
        )
        self.assertEqual(r_open, 0.0)
        self.assertGreater(r_cov, 0.0)

    def test_wind_curve_is_sublinear(self) -> None:
        r0 = physics.compute_outdoor_rate(18.0, 50.0, 0.0, 0.0, False)
        r8 = physics.compute_outdoor_rate(18.0, 50.0, 8.0, 0.0, False)
        r18 = physics.compute_outdoor_rate(18.0, 50.0, 18.0, 0.0, False)
        r26 = physics.compute_outdoor_rate(18.0, 50.0, 26.0, 0.0, False)
        self.assertGreater(r8 - r0, r26 - r18)

    def test_wind_and_sun_exposure_affect_rate(self) -> None:
        exposed_sun = physics.compute_outdoor_rate(
            temp_c=22.0,
            rh_pct=45.0,
            wind_kmh=15.0,
            sun=0.643,
            is_raining=False,
            wind_exposure=const.WIND_EXPOSED,
            sun_exposure=const.SUN_FULL,
        )
        sheltered_shade = physics.compute_outdoor_rate(
            temp_c=22.0,
            rh_pct=45.0,
            wind_kmh=15.0,
            sun=0.643,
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
                sun=0.129,
                condition="rainy" if h == 2 else "partlycloudy",
                precipitation_probability=80.0 if h == 2 else 10.0,
            )
            for h in range(12)
        ]
        current = physics.OutdoorConditions(
            temp_c=11.0, rh_pct=58.0, wind_kmh=16.0, wind_gust_kmh=24.0, sun=0.064
        )
        zone = physics.ZoneSpec(zone_id="z1", name="Terrace", zone_type=const.ZONE_TYPE_OUTDOOR)
        sim = physics.simulate_outdoor_drying(
            physics.TOTAL_EFFECTIVE_UNITS,
            current,
            forecast,
            zone,
            rain_prob_threshold=60,
            now_dt=now,
        )
        self.assertTrue(sim.completed)
        self.assertEqual(sim.first_rain_in_hours, 2)
        self.assertEqual(sim.first_rain_prob, 80)
        self.assertEqual(sim.max_wind_gust_kmh, 42.0)

    def test_simulation_without_forecast_falls_back(self) -> None:
        now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
        current = physics.OutdoorConditions(
            temp_c=20.0, rh_pct=45.0, wind_kmh=15.0, wind_gust_kmh=20.0, sun=0.514
        )
        zone = physics.ZoneSpec(zone_id="z1", name="Terrace", zone_type=const.ZONE_TYPE_OUTDOOR)
        sim = physics.simulate_outdoor_drying(
            physics.TOTAL_EFFECTIVE_UNITS, current, [], zone, now_dt=now
        )
        self.assertTrue(sim.completed)
        self.assertGreater(sim.hours, 0.5)
        self.assertLess(sim.hours, 12.0)

    def test_advance_progress_heavy_and_rewet(self) -> None:
        p1 = physics.advance_progress(0.0, 20.0, const.LOAD_FACTORS[const.LOAD_NORMAL], 30.0)
        self.assertAlmostEqual(p1, 10.0, places=3)
        p_heavy = physics.advance_progress(0.0, 20.0, const.LOAD_FACTORS[const.LOAD_HEAVY], 30.0)
        self.assertLess(p_heavy, p1)
        p_wet = physics.advance_progress(10.0, 0.0, const.LOAD_FACTORS[const.LOAD_NORMAL], 30.0, is_getting_wet=True)
        self.assertAlmostEqual(p_wet, 4.0, places=3)
        p_cap = physics.advance_progress(99.0, 20.0, const.LOAD_FACTORS[const.LOAD_LIGHT], 240.0)
        self.assertEqual(p_cap, 100.0)

    def test_cold_outdoor_light_breeze_slower_than_warm_indoor(self) -> None:
        r_outdoor = physics.compute_outdoor_rate(
            temp_c=9.7,
            rh_pct=59.5,
            wind_kmh=5.1,
            sun=0.0,
            is_raining=False,
            zone_type=const.ZONE_TYPE_OUTDOOR,
            wind_exposure=const.WIND_PARTIAL,
            sun_exposure=const.SUN_PARTIAL,
        )
        r_indoor = physics.compute_indoor_rate(
            physics.IndoorConditions(
                temp_c=21.1,
                rh_pct=52.3,
                outdoor_ah_gm3=5.5,
                window_open=False,
            )
        )
        self.assertLess(r_outdoor, r_indoor)

    def test_persistent_microclimate_bias_floor(self) -> None:
        now = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
        # Forecast is 6 °C colder and 20% more humid than local sensor
        forecast = [
            physics.HourlyForecastPoint(
                dt=now + timedelta(hours=h),
                temp_c=4.0,
                rh_pct=82.0,
                wind_kmh=5.0,
                sun=0.0,
            )
            for h in range(24)
        ]
        zone = physics.ZoneSpec(
            zone_id="z1",
            name="Terrace",
            zone_type=const.ZONE_TYPE_OUTDOOR,
            wind_exposure=const.WIND_PARTIAL,
            sun_exposure=const.SUN_PARTIAL,
        )
        warm_local = physics.OutdoorConditions(temp_c=10.0, rh_pct=62.0, wind_kmh=5.0, sun=0.0)
        cold_local = physics.OutdoorConditions(temp_c=4.0, rh_pct=82.0, wind_kmh=5.0, sun=0.0)
        sim_warm = physics.simulate_outdoor_drying(
            physics.TOTAL_EFFECTIVE_UNITS * 1.55, warm_local, forecast, zone, now_dt=now
        )
        sim_cold = physics.simulate_outdoor_drying(
            physics.TOTAL_EFFECTIVE_UNITS * 1.55, cold_local, forecast, zone, now_dt=now
        )
        # Persistent bias floor keeps a clear gap well past hour 4
        self.assertLess(sim_warm.hours, sim_cold.hours - 5.0)

    def test_calibration_feedback_censoring_rules(self) -> None:
        u = physics.TOTAL_EFFECTIVE_UNITS
        # No feedback / too short
        self.assertFalse(
            physics.compute_calibration_update(1.0, u, const.FEEDBACK_NONE, 5.0).applied
        )
        self.assertFalse(
            physics.compute_calibration_update(1.0, 5.0, const.FEEDBACK_JUST_RIGHT, 0.2).applied
        )
        # Just right adjusts both ways within +-12%, but slower only if the load was damp when
        # it should have been dry. Otherwise it may have been dry for hours.
        jr_fast = physics.compute_calibration_update(1.0, u * 0.70, const.FEEDBACK_JUST_RIGHT, 6.0)
        jr_late = physics.compute_calibration_update(1.0, u * 1.40, const.FEEDBACK_JUST_RIGHT, 12.0)
        jr_slow = physics.compute_calibration_update(
            1.0,
            u,
            const.FEEDBACK_JUST_RIGHT,
            12.0,
            uncounted_units=u * 0.40,
            damp_units=u * 1.27,
        )
        self.assertTrue(jr_fast.applied)
        self.assertGreater(jr_fast.new_factor, 1.0)
        self.assertLessEqual(jr_fast.new_factor, 1.12)
        self.assertEqual(jr_late.new_factor, 1.0)
        self.assertTrue(jr_slow.applied)
        self.assertLess(jr_slow.new_factor, 1.0)
        self.assertGreaterEqual(jr_slow.new_factor, 0.88)
        # Already dry (left-censored): NEVER slows down; only nudges up when ratio < 0.88
        ad_late = physics.compute_calibration_update(1.0, u * 1.50, const.FEEDBACK_ALREADY_DRY, 16.0)
        ad_early = physics.compute_calibration_update(1.0, u * 0.65, const.FEEDBACK_ALREADY_DRY, 5.0)
        self.assertFalse(ad_late.applied)
        self.assertEqual(ad_late.new_factor, 1.0)
        self.assertTrue(ad_early.applied)
        self.assertGreater(ad_early.new_factor, 1.0)
        self.assertLessEqual(ad_early.new_factor, 1.10)
        # Still damp (right-censored): NEVER speeds up; only nudges down when ratio > 0.88
        sd_early = physics.compute_calibration_update(1.0, u * 0.60, const.FEEDBACK_STILL_DAMP, 4.0)
        sd_late = physics.compute_calibration_update(1.0, u * 1.15, const.FEEDBACK_STILL_DAMP, 10.0)
        self.assertFalse(sd_early.applied)
        self.assertEqual(sd_early.new_factor, 1.0)
        self.assertTrue(sd_late.applied)
        self.assertLess(sd_late.new_factor, 1.0)
        self.assertGreaterEqual(sd_late.new_factor, 0.90)

    def test_still_damp_load_dries_again(self) -> None:
        load = physics.SessionState(
            started_at=datetime(2026, 6, 1, 10, tzinfo=UTC),
            progress_pct=100.0,
            delivered_units=physics.TOTAL_EFFECTIVE_UNITS * 1.2,
            initial_units=physics.TOTAL_EFFECTIVE_UNITS,
            dry_event_sent=True,
        )
        physics.set_back_damp_load(load)
        self.assertAlmostEqual(load.progress_pct, physics.STILL_DAMP_PROGRESS_PCT)
        self.assertFalse(load.dry_event_sent)
        # It needs 15% more than it got, which is also what calibration assumes
        missing = physics.remaining_effective_units(load.progress_pct)
        self.assertAlmostEqual(load.delivered_units * 1.15, physics.TOTAL_EFFECTIVE_UNITS)
        self.assertAlmostEqual(load.delivered_units + missing, physics.TOTAL_EFFECTIVE_UNITS)
        self.assertLessEqual(load.initial_units, load.delivered_units)
        # Saying it twice doesn't count twice
        again = physics.compute_calibration_update(
            1.0, load.delivered_units, const.FEEDBACK_STILL_DAMP, 10.0
        )
        self.assertFalse(again.applied)

    def test_still_damp_counts_all_the_drying_it_got(self) -> None:
        load = physics.SessionState(started_at=datetime(2026, 6, 1, 10, tzinfo=UTC))
        factor = 1.0
        for _ in range(3):
            missing = physics.TOTAL_EFFECTIVE_UNITS - load.delivered_units
            physics.advance_session(load, missing, 60.0)
            result = physics.compute_calibration_update(
                factor,
                load.delivered_units,
                const.FEEDBACK_STILL_DAMP,
                10.0,
                uncounted_units=load.uncounted_units,
                damp_units=load.damp_units,
            )
            physics.set_back_damp_load(load, result.new_factor / factor)
            # Each time says more than the one before
            self.assertLess(result.new_factor, factor * 0.98)
            factor = result.new_factor
        self.assertAlmostEqual(
            load.damp_units, load.delivered_units + load.uncounted_units, places=6
        )

    def test_forecast_rain_makes_the_load_wetter(self) -> None:
        """The estimate is what tracking the load through the same weather gives."""
        now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
        rain_hours = {3, 4, 5}
        forecast = [
            physics.HourlyForecastPoint(
                dt=now + timedelta(hours=h),
                temp_c=12.0,
                rh_pct=65.0,
                wind_kmh=10.0,
                condition="rainy" if h in rain_hours else "cloudy",
            )
            for h in range(48)
        ]
        current = physics.OutdoorConditions(temp_c=12.0, rh_pct=65.0, wind_kmh=10.0)
        for load_type in (const.LOAD_NORMAL, const.LOAD_HEAVY):
            for zone_type in (const.ZONE_TYPE_OUTDOOR, const.ZONE_TYPE_OUTDOOR_COVERED):
                with self.subTest(load_type=load_type, zone_type=zone_type):
                    zone = physics.ZoneSpec(zone_id="z", name="Terrace", zone_type=zone_type)
                    factor = physics.load_factor_for(load_type)
                    sim = physics.simulate_outdoor_drying(
                        physics.TOTAL_EFFECTIVE_UNITS * factor,
                        current,
                        forecast,
                        zone,
                        now_dt=now,
                        load_factor=factor,
                    )
                    progress, minutes = 0.0, 0
                    while progress < 100.0:
                        rain = minutes // 60 in rain_hours
                        rate = physics.compute_outdoor_rate(
                            12.0, 65.0, 10.0, 0.0, rain, zone_type=zone_type
                        )
                        wet = rain and zone_type == const.ZONE_TYPE_OUTDOOR
                        progress = physics.advance_progress(
                            progress, rate, factor, 1.0, is_getting_wet=wet
                        )
                        minutes += 1
                    self.assertAlmostEqual(sim.hours, minutes / 60.0, delta=0.1)

    def test_damp_load_that_should_be_damp_keeps_its_progress(self) -> None:
        units = physics.TOTAL_EFFECTIVE_UNITS - physics.remaining_effective_units(60.0)
        load = physics.SessionState(
            started_at=datetime(2026, 6, 1, 10, tzinfo=UTC),
            progress_pct=60.0,
            delivered_units=units,
        )
        physics.set_back_damp_load(load)
        self.assertEqual(load.progress_pct, 60.0)
        self.assertAlmostEqual(load.delivered_units, units)

    def test_move_alternatives_indoor_and_outdoor(self) -> None:
        now = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
        indoor_spec = physics.ZoneSpec(
            zone_id="z_in",
            name="Office",
            zone_type=const.ZONE_TYPE_INDOOR,
        )
        indoor_cond = physics.IndoorConditions(temp_c=21.5, rh_pct=50.0, outdoor_ah_gm3=5.5)
        indoor_rate = physics.compute_indoor_rate(indoor_cond, 1.0)

        alt_in = physics.compute_move_alternative_indoor(
            dst_spec=indoor_spec,
            dst_rate_pct_h=indoor_rate,
            progress_pct=20.0,
            load_factor=const.LOAD_FACTORS[const.LOAD_HEAVY],
            current_remaining_hours=15.0,
            now_dt=now,
        )
        self.assertLess(alt_in.time_remaining_hours, 15.0)
        self.assertLess(alt_in.delta_hours, -0.3)
        self.assertTrue(alt_in.faster)
        self.assertFalse(alt_in.rain_risk)
        self.assertIsNotNone(alt_in.estimated_ready)
        in_dict = alt_in.as_dict()
        for key in (
            "zone_id",
            "zone_name",
            "zone_type",
            "time_remaining_hours",
            "estimated_ready",
            "delta_hours",
            "faster",
            "rain_risk",
            "exceeds_48h",
        ):
            self.assertIn(key, in_dict)

        outdoor_spec = physics.ZoneSpec(
            zone_id="z_out",
            name="Terrace",
            zone_type=const.ZONE_TYPE_OUTDOOR,
            wind_exposure=const.WIND_PARTIAL,
            sun_exposure=const.SUN_PARTIAL,
        )
        rainy_current = physics.OutdoorConditions(
            temp_c=8.0, rh_pct=90.0, wind_kmh=4.0, is_raining=True
        )
        rainy_forecast = [
            physics.HourlyForecastPoint(
                dt=now + timedelta(hours=i),
                temp_c=8.0,
                rh_pct=90.0,
                wind_kmh=4.0,
                precipitation_probability=90.0,
                condition="rainy",
            )
            for i in range(1, 24)
        ]
        alt_out = physics.compute_move_alternative_outdoor(
            dst_spec=outdoor_spec,
            dst_current=rainy_current,
            forecast=rainy_forecast,
            progress_pct=20.0,
            load_factor=const.LOAD_FACTORS[const.LOAD_NORMAL],
            current_remaining_hours=6.0,
            rain_prob_threshold=40.0,
            now_dt=now,
        )
        self.assertTrue(alt_out.rain_risk)
        self.assertGreater(alt_out.delta_hours, 0.3)
        self.assertFalse(alt_out.faster)

    def test_hour_rollover_interpolation_is_continuous(self) -> None:
        base = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
        # Warming morning followed by cold night (same cliff shape as Madrid winter)
        temps = [5.5, 8.1, 9.3, 10.6, 11.6, 12.1, 12.3, 11.6, 10.3, 9.3, 8.1, 7.6,
                 6.6, 5.8, 5.1, 4.3, 3.9, 3.4, 2.9, 2.6, 2.1, 1.6, 1.6, 2.1, 3.6]
        rhs = [78.0, 72.0, 64.0, 60.0, 58.0, 56.0, 58.0, 60.0, 64.0, 68.0, 72.0, 76.0,
               80.0, 84.0, 88.0, 88.0, 88.0, 92.0, 92.0, 92.0, 92.0, 96.0, 96.0, 92.0, 88.0]
        suns = [0.03, 0.09, 0.21, 0.27, 0.27, 0.24, 0.18, 0.09, 0.01] + [0.0] * 16
        full_fc = [
            physics.HourlyForecastPoint(
                dt=base + timedelta(hours=i),
                temp_c=temps[i],
                rh_pct=rhs[i],
                wind_kmh=5.5,
                sun=suns[i],
                condition="partlycloudy",
            )
            for i in range(len(temps))
        ]
        zone = physics.ZoneSpec(
            zone_id="z1",
            name="Terrace",
            zone_type=const.ZONE_TYPE_OUTDOOR,
            wind_exposure=const.WIND_PARTIAL,
            sun_exposure=const.SUN_PARTIAL,
        )
        rem = physics.TOTAL_EFFECTIVE_UNITS * physics.load_factor_for(const.LOAD_HEAVY) * 0.90

        fc_10 = full_fc[1:]   # starts at 10:00Z
        fc_11 = full_fc[2:]   # rolled over to 11:00Z

        def _sim_at(fc, minute: int, bias_t: float = 2.5, bias_rh: float = -14.0) -> float:
            now = datetime(2026, 12, 23, 10, minute, tzinfo=UTC)
            frac = minute / 60.0
            t_cur = fc_10[0].temp_c + frac * (fc_10[1].temp_c - fc_10[0].temp_c) + bias_t
            rh_cur = fc_10[0].rh_pct + frac * (fc_10[1].rh_pct - fc_10[0].rh_pct) + bias_rh
            sun_cur = fc_10[0].sun + frac * (fc_10[1].sun - fc_10[0].sun)
            cur = physics.OutdoorConditions(temp_c=t_cur, rh_pct=rh_cur, wind_kmh=5.5, sun=sun_cur)
            return physics.simulate_outdoor_drying(rem, cur, fc, zone, now_dt=now).hours

        h_1000 = _sim_at(fc_10, 0)
        h_1030 = _sim_at(fc_10, 30)
        h_1059 = _sim_at(fc_10, 59)

        now_1100 = datetime(2026, 12, 23, 11, 0, tzinfo=UTC)
        cur_1100 = physics.OutdoorConditions(
            temp_c=fc_11[0].temp_c + 2.5,
            rh_pct=fc_11[0].rh_pct - 14.0,
            wind_kmh=5.5,
            sun=fc_11[0].sun,
        )
        h_1100 = physics.simulate_outdoor_drying(rem, cur_1100, fc_11, zone, now_dt=now_1100).hours

        self.assertLess(abs(h_1059 - h_1100), 0.3)
        self.assertLess(abs(h_1000 - h_1030), 1.0)
        self.assertLess(abs(h_1030 - h_1059), 1.0)

    def test_optimal_move_time_outdoor_to_indoor_afternoon_crossover(self) -> None:
        now = datetime(2026, 12, 23, 13, 0, tzinfo=UTC)
        # Warm sunny afternoon (13:00-17:00) faster than indoor, then cold night from 17:00 onward
        temps = [17.0, 18.0, 17.5, 16.5, 7.0, 5.0, 4.0, 3.0, 2.0, 2.0] + [2.0] * 14
        rhs = [42.0, 40.0, 42.0, 45.0, 75.0, 82.0, 86.0, 90.0, 92.0, 92.0] + [92.0] * 14
        suns = [0.32, 0.32, 0.26, 0.19] + [0.0] * 20
        forecast = [
            physics.HourlyForecastPoint(
                dt=now + timedelta(hours=i),
                temp_c=temps[i],
                rh_pct=rhs[i],
                wind_kmh=8.0,
                sun=suns[i],
                condition="sunny" if i < 4 else "clear-night",
            )
            for i in range(len(temps))
        ]
        out_spec = physics.ZoneSpec(
            zone_id="z_out",
            name="Terraza",
            zone_type=const.ZONE_TYPE_OUTDOOR,
            wind_exposure=const.WIND_PARTIAL,
            sun_exposure=const.SUN_PARTIAL,
        )
        in_spec = physics.ZoneSpec(
            zone_id="z_in",
            name="Office",
            zone_type=const.ZONE_TYPE_INDOOR,
        )
        cur_out = physics.OutdoorConditions(temp_c=17.0, rh_pct=42.0, wind_kmh=8.0, sun=0.321)
        in_rate = physics.compute_indoor_rate(
            physics.IndoorConditions(temp_c=19.5, rh_pct=50.0, outdoor_ah_gm3=6.0), 1.0
        )
        rem_units = physics.remaining_effective_units(10.0) * physics.load_factor_for(const.LOAD_HEAVY)
        stay_hours = physics.simulate_outdoor_drying(
            rem_units, cur_out, forecast, out_spec, now_dt=now
        ).hours
        src_sched = physics.build_outdoor_schedule(cur_out, forecast, out_spec, 60, now)
        alt = physics.compute_move_alternative_indoor(
            dst_spec=in_spec,
            dst_rate_pct_h=in_rate,
            progress_pct=10.0,
            load_factor=const.LOAD_FACTORS[const.LOAD_HEAVY],
            current_remaining_hours=stay_hours,
            now_dt=now,
            src_schedule=src_sched,
            src_open_air=True,
        )
        self.assertEqual(alt.best_move_timing, "later")
        self.assertIsNotNone(alt.best_move_at)
        self.assertEqual(alt.best_move_at.hour, 17)
        self.assertLess(alt.best_move_total_hours, alt.time_remaining_hours)
        self.assertGreater(alt.best_move_saving_hours, 2.0)

    def test_optimal_move_time_indoor_to_outdoor_morning_and_rain_guard(self) -> None:
        now = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
        # Cold damp morning (08:00-11:00), then warm sunny windy terrace from 11:00 onward
        temps = [6.0, 7.0, 8.0, 19.0, 21.0, 22.0, 22.0, 21.0, 20.0, 18.0] + [16.0] * 14
        rhs = [88.0, 84.0, 78.0, 38.0, 34.0, 32.0, 32.0, 35.0, 40.0, 45.0] + [50.0] * 14
        suns = [0.0, 0.03, 0.1, 0.39, 0.51, 0.51, 0.45, 0.32, 0.19, 0.06] + [0.0] * 14
        dry_fc = [
            physics.HourlyForecastPoint(
                dt=now + timedelta(hours=i),
                temp_c=temps[i],
                rh_pct=rhs[i],
                wind_kmh=10.0 if i >= 3 else 2.0,
                sun=suns[i],
                condition="sunny" if i >= 3 else "cloudy",
            )
            for i in range(len(temps))
        ]
        out_spec = physics.ZoneSpec(
            zone_id="z_out",
            name="Terraza",
            zone_type=const.ZONE_TYPE_OUTDOOR,
            wind_exposure=const.WIND_PARTIAL,
            sun_exposure=const.SUN_PARTIAL,
        )
        cur_out = physics.OutdoorConditions(temp_c=6.0, rh_pct=88.0, wind_kmh=2.0, sun=0.0)
        in_rate = physics.compute_indoor_rate(
            physics.IndoorConditions(temp_c=19.0, rh_pct=58.0, outdoor_ah_gm3=6.0), 1.0
        )
        rem_units = physics.remaining_effective_units(0.0) * physics.load_factor_for(const.LOAD_NORMAL)
        stay_hours = physics.hours_at_rate(rem_units, in_rate)

        alt_dry = physics.compute_move_alternative_outdoor(
            dst_spec=out_spec,
            dst_current=cur_out,
            forecast=dry_fc,
            progress_pct=0.0,
            load_factor=const.LOAD_FACTORS[const.LOAD_NORMAL],
            current_remaining_hours=stay_hours,
            rain_prob_threshold=60.0,
            now_dt=now,
            src_indoor_rate=in_rate,
        )
        self.assertEqual(alt_dry.best_move_timing, "later")
        self.assertIsNotNone(alt_dry.best_move_at)
        self.assertEqual(alt_dry.best_move_at.hour, 11)

        # Rain arrives at 13:00 and lasts through the afternoon -> never recommend moving out into rain
        rain_fc = [
            physics.HourlyForecastPoint(
                dt=p.dt,
                temp_c=p.temp_c,
                rh_pct=92.0 if i >= 5 else p.rh_pct,
                wind_kmh=p.wind_kmh,
                sun=0.0 if i >= 5 else p.sun,
                condition="rainy" if i >= 5 else p.condition,
                precipitation_probability=90.0 if i >= 5 else 0.0,
            )
            for i, p in enumerate(dry_fc)
        ]
        alt_rain = physics.compute_move_alternative_outdoor(
            dst_spec=out_spec,
            dst_current=cur_out,
            forecast=rain_fc,
            progress_pct=0.0,
            load_factor=const.LOAD_FACTORS[const.LOAD_NORMAL],
            current_remaining_hours=stay_hours,
            rain_prob_threshold=60.0,
            now_dt=now,
            src_indoor_rate=in_rate,
        )
        self.assertEqual(alt_rain.best_move_timing, "not_needed")

    def test_indoor_schedule_respects_heating_turn_off_and_turn_on(self) -> None:
        blocks = {day: [(10 * 3600 + 30 * 60, 22 * 3600 + 30 * 60)] for day in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
        )}
        cond_on = physics.IndoorConditions(
            temp_c=20.0,
            rh_pct=45.0,
            outdoor_ah_gm3=5.8,
            heater_active=True,
            heating_schedule_on=True,
        )
        now_eve = datetime(2026, 12, 23, 21, 0, tzinfo=UTC)  # turns off at 22:30
        sched_eve = physics.build_indoor_schedule_from_conditions(
            cond=cond_on,
            calibration_factor=1.0,
            now_dt=now_eve,
            local_tz=UTC,
            weekly_blocks=blocks,
        )
        flat_rate = physics.compute_indoor_rate(cond_on, 1.0)
        flat_hours = physics.hours_at_rate(
            physics.TOTAL_EFFECTIVE_UNITS * 1.55, flat_rate
        )
        sched_hours = physics.estimate_indoor_schedule_hours(
            physics.TOTAL_EFFECTIVE_UNITS * 1.55, sched_eve
        )
        # Heating turning off at 22:30 slows drying significantly overnight
        self.assertGreater(sched_hours, flat_hours + 0.8)

        # Starting while OFF at 09:00 and turning ON at 10:30 speeds drying vs flat OFF
        cond_off = physics.IndoorConditions(
            temp_c=18.5,
            rh_pct=49.0,
            outdoor_ah_gm3=5.8,
            heater_active=True,
            heating_schedule_on=False,
        )
        now_morn = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
        sched_morn = physics.build_indoor_schedule_from_conditions(
            cond=cond_off,
            calibration_factor=1.0,
            now_dt=now_morn,
            local_tz=UTC,
            weekly_blocks=blocks,
        )
        flat_off_hours = physics.hours_at_rate(
            physics.TOTAL_EFFECTIVE_UNITS * 1.55, physics.compute_indoor_rate(cond_off, 1.0)
        )
        sched_morn_hours = physics.estimate_indoor_schedule_hours(
            physics.TOTAL_EFFECTIVE_UNITS * 1.55, sched_morn
        )
        self.assertLess(sched_morn_hours, flat_off_hours - 0.8)

        # heater_active=False stays flat even with weekly_blocks
        cond_no_heater = physics.IndoorConditions(
            temp_c=20.0,
            rh_pct=45.0,
            outdoor_ah_gm3=5.8,
            heater_active=False,
            heating_schedule_on=True,
        )
        sched_no_heater = physics.build_indoor_schedule_from_conditions(
            cond=cond_no_heater,
            calibration_factor=1.0,
            now_dt=now_eve,
            local_tz=UTC,
            weekly_blocks=blocks,
        )
        self.assertAlmostEqual(
            physics.estimate_indoor_schedule_hours(physics.TOTAL_EFFECTIVE_UNITS, sched_no_heater),
            physics.hours_at_rate(
                physics.TOTAL_EFFECTIVE_UNITS, physics.compute_indoor_rate(cond_no_heater, 1.0)
            ),
            places=2,
        )

    def test_boost_what_if_scenario_in_move_alternative(self) -> None:
        now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
        in_spec = physics.ZoneSpec(
            zone_id="z_in", name="Office", zone_type=const.ZONE_TYPE_INDOOR
        )
        base_cond = physics.IndoorConditions(
            temp_c=20.0, rh_pct=45.0, outdoor_ah_gm3=5.8, heater_active=True, heating_schedule_on=True
        )
        boost_cond = physics.IndoorConditions(
            temp_c=20.0,
            rh_pct=45.0,
            outdoor_ah_gm3=5.8,
            heater_active=True,
            heating_schedule_on=True,
            manual_boost_active=True,
        )
        dst_sched = physics.build_indoor_schedule_from_conditions(
            cond=base_cond, calibration_factor=1.0, now_dt=now
        )
        dst_boost_sched = physics.build_indoor_schedule_from_conditions(
            cond=boost_cond, calibration_factor=1.0, now_dt=now
        )
        alt = physics.compute_move_alternative_indoor(
            dst_spec=in_spec,
            dst_rate_pct_h=physics.compute_indoor_rate(base_cond, 1.0),
            progress_pct=15.0,
            load_factor=const.LOAD_FACTORS[const.LOAD_HEAVY],
            current_remaining_hours=24.0,
            now_dt=now,
            dst_schedule=dst_sched,
            dst_boost_schedule=dst_boost_sched,
        )
        self.assertIsNotNone(alt.time_remaining_boost_hours)
        self.assertIsNotNone(alt.estimated_ready_boost)
        self.assertLess(alt.time_remaining_boost_hours, alt.time_remaining_hours)
        d = alt.as_dict()
        self.assertIn("time_remaining_boost_hours", d)
        self.assertIn("estimated_ready_boost", d)
        self.assertEqual(d["time_remaining_boost_hours"], alt.time_remaining_boost_hours)


class TestSunStrength(unittest.TestCase):
    """The sun counts for the heat that gets through the clouds."""

    def test_height_of_the_sun(self) -> None:
        self.assertEqual(physics.sun_strength(-5.0, "sunny"), 0.0)
        self.assertAlmostEqual(physics.sun_strength(0.01, "sunny"), 0.0, places=3)
        # Noon in Madrid in December and June. The UV index is 7 times lower in December.
        self.assertAlmostEqual(physics.sun_strength(26.0, "sunny"), 0.47, delta=0.01)
        self.assertEqual(physics.sun_strength(73.0, "sunny"), 1.0)

    def test_clouds(self) -> None:
        by_condition = [
            physics.sun_strength(60.0, condition)
            for condition in ("sunny", "partlycloudy", "cloudy", "fog", "rainy")
        ]
        self.assertEqual(by_condition, sorted(by_condition, reverse=True))
        self.assertEqual(len(set(by_condition)), 5)

        clear = physics.sun_strength(60.0, "sunny")
        overcast = physics.sun_strength(60.0, "cloudy", cloud_coverage_pct=100.0)
        half = physics.sun_strength(60.0, "cloudy", cloud_coverage_pct=50.0)
        self.assertAlmostEqual(overcast / clear, 0.25, delta=0.01)
        self.assertAlmostEqual(half / clear, 0.93, delta=0.01)

    def test_reported_uv(self) -> None:
        cloudy = physics.sun_strength(60.0, "cloudy")
        # That of a clear sky does not hide the clouds
        self.assertEqual(physics.sun_strength(60.0, "cloudy", reported_uv=8.0), cloudy)
        # A provider that already counts the clouds knows best
        self.assertLess(physics.sun_strength(60.0, "cloudy", reported_uv=1.0), cloudy / 2)
        # It is about 0 in low sun, which still gives heat
        low = physics.sun_strength(10.0, "sunny")
        self.assertGreater(low, 0.1)
        self.assertEqual(physics.sun_strength(10.0, "sunny", reported_uv=0.0), low)


class TestHourlyForecast(unittest.TestCase):
    """Forecasts with a point every few hours are filled in."""

    now = datetime(2026, 6, 1, 10, 30, tzinfo=UTC)

    def _point(self, hour: int, temp_c: float = 20.0, **values: object) -> object:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        return physics.HourlyForecastPoint(
            dt=start + timedelta(hours=hour), temp_c=temp_c, **values
        )

    def test_hourly_points_stay_as_they_are(self) -> None:
        points = [self._point(hour, 10.0 + hour, uv_index=2.0) for hour in range(10, 40)]
        self.assertEqual(physics.hourly_forecast(points, self.now), points)

    def test_three_hourly_points(self) -> None:
        points = [
            self._point(9, 10.0, rh_pct=80.0),
            self._point(12, 16.0, rh_pct=50.0, condition="rainy", precipitation_mm=3.0),
            self._point(15, 16.0),
        ]
        hourly = physics.hourly_forecast(points, self.now)

        self.assertEqual([point.dt.hour for point in hourly], [9, 10, 11, 12, 13, 14, 15])
        self.assertEqual([round(point.temp_c) for point in hourly], [10, 12, 14, 16, 16, 16, 16])
        self.assertEqual([point.rh_pct for point in hourly[:4]], [80.0, 70.0, 60.0, 50.0])
        rainy = [point.dt.hour for point in hourly if point.precipitation_mm]
        self.assertEqual(rainy, [12, 13, 14])

    def test_current_weather_covers_the_time_until_the_first_point(self) -> None:
        points = [self._point(12, 16.0, condition="rainy"), self._point(15, 16.0)]
        current = self._point(0, 10.0, condition="cloudy")
        hourly = physics.hourly_forecast(points, self.now, current)

        self.assertEqual([point.dt.hour for point in hourly[:3]], [10, 11, 12])
        self.assertEqual([point.temp_c for point in hourly[:3]], [10.0, 13.0, 16.0])
        self.assertEqual([p.condition for p in hourly[:3]], ["cloudy", "cloudy", "rainy"])

    def test_first_point_covers_the_time_before_it_without_current_weather(self) -> None:
        rain = {"condition": "rainy", "precipitation_mm": 2.0, "precipitation_probability": 90.0}
        hourly = physics.hourly_forecast([self._point(13, 16.0, **rain)], self.now)

        self.assertEqual([point.dt.hour for point in hourly], [10, 11, 12, 13])
        self.assertEqual({point.temp_c for point in hourly}, {16.0})
        self.assertEqual([p.condition for p in hourly], ["", "", "", "rainy"])
        self.assertEqual([p.precipitation_mm for p in hourly], [0.0, 0.0, 0.0, 2.0])
        self.assertEqual([p.precipitation_probability for p in hourly], [0.0, 0.0, 0.0, 90.0])

    def test_past_points_do_not_shorten_the_forecast(self) -> None:
        points = [self._point(hour) for hour in range(-38, 120)]
        hourly = physics.hourly_forecast(points, self.now)
        self.assertEqual(hourly[0].dt.hour, 10)
        self.assertGreaterEqual(hourly[-1].dt - self.now, timedelta(hours=48))

    def test_old_forecast(self) -> None:
        self.assertEqual(physics.hourly_forecast([self._point(8)], self.now), [])
        self.assertEqual(physics.hourly_forecast([], self.now, self._point(10)), [])


class TestSpinSpeed(unittest.TestCase):
    """The slower the washing machine spins, the more water has to dry."""

    def test_drying_time_follows_the_water_left(self) -> None:
        factors = [
            physics.load_factor_for(const.LOAD_NORMAL, speed) for speed in range(300, 1900, 100)
        ]
        self.assertEqual(factors, sorted(factors, reverse=True))
        self.assertEqual(physics.load_factor_for(const.LOAD_NORMAL, 1200), 1.0)
        self.assertAlmostEqual(physics.load_factor_for(const.LOAD_NORMAL, 800), 70 / 52)
        self.assertAlmostEqual(physics.load_factor_for(const.LOAD_NORMAL, 1000), 61 / 52)
        self.assertAlmostEqual(physics.load_factor_for(const.LOAD_HEAVY, 1600), 1.55 * 44 / 52)
        # Speeds beyond the known ones
        self.assertEqual(factors[0], factors[1])
        self.assertEqual(factors[-1], factors[-3])

    def test_correcting_the_spin_speed(self) -> None:
        """A corrected load is as far as one that had the right speed from the start."""
        start = datetime(2026, 6, 1, 10, tzinfo=UTC)
        right = physics.SessionState(started_at=start, spin_speed=800)
        corrected = physics.SessionState(started_at=start)
        for load in (right, corrected):
            physics.advance_session(load, 15.0, 240.0)
        self.assertGreater(corrected.progress_pct, right.progress_pct)

        physics.correct_load(corrected, spin_speed=800, load_size=const.LOAD_SIZE_LARGE)

        self.assertAlmostEqual(corrected.progress_pct, right.progress_pct)
        self.assertAlmostEqual(corrected.delivered_units, right.delivered_units)
        self.assertEqual(corrected.load_type, const.LOAD_NORMAL)
        self.assertEqual(corrected.load.size, 1.5)


class TestStartOptions(unittest.TestCase):
    """When to hang a load."""

    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 7, 1, 20, 20, tzinfo=madrid)

    def _options(
        self,
        rates: dict[int, float],
        rain: tuple[int, ...] = (),
        known_hours: int = 48,
        hours_now: float = 12.0,
        zone_type: str = const.ZONE_TYPE_OUTDOOR,
        slowdown: tuple[float, ...] = (),
    ) -> list[object]:
        """Return the options with a drying rate from each hour on, counted from now."""
        slots = physics.hourly_slots(self.now, self.madrid)
        schedule = [
            (start, hours, rates[max(hour for hour in rates if hour <= i)], i in rain)
            for i, (start, hours, _, _) in enumerate(slots)
        ]
        return physics.find_start_options(
            physics.ZoneSpec(zone_id="z", name="Terrace", zone_type=zone_type),
            schedule,
            physics.Load(),
            hours_now=hours_now,
            known_until=self.now + timedelta(hours=known_hours),
            local_tz=self.madrid,
            slowdown=slowdown,
        )

    def test_slots_start_on_the_hour(self) -> None:
        slots = physics.hourly_slots(self.now, self.madrid)
        self.assertEqual(len(slots), 48)
        self.assertEqual(slots[0][0], self.now)
        self.assertAlmostEqual(slots[0][1], 2 / 3)
        self.assertEqual({start.minute for start, *_ in slots[1:]}, {0})
        self.assertEqual(slots[1][0], self.now.replace(hour=21, minute=0))
        # Also where the time zone is half an hour off
        slots = physics.hourly_slots(self.now, ZoneInfo("Asia/Kolkata"))
        self.assertEqual(slots[1][0].astimezone(ZoneInfo("Asia/Kolkata")).minute, 0)
        self.assertAlmostEqual(slots[0][1], 1 / 6)

    def test_waits_for_the_sun(self) -> None:
        # Fast from 9:00 to 19:00, which is 13 hours after now
        now, later = options = self._options({0: 5.0, 13: 30.0, 23: 5.0})
        self.assertEqual((now.wait_hours, now.drying_hours), (0.0, 12.0))
        self.assertEqual(later.start, datetime(2026, 7, 2, 9, 0, tzinfo=self.madrid))
        self.assertAlmostEqual(later.drying_hours, physics.TOTAL_EFFECTIVE_UNITS / 30)
        self.assertAlmostEqual(later.wait_hours, 12 + 2 / 3)
        self.assertEqual(
            later.estimated_ready, later.start + timedelta(hours=later.drying_hours)
        )
        self.assertIs(physics.choose_start(options), later)

    def test_does_not_wait_for_little(self) -> None:
        # Waiting saves hours of drying, but takes too long for that
        options = self._options({0: 10.0, 13: 13.5})
        self.assertLess(options[1].drying_hours, options[0].drying_hours - 3.0)
        self.assertIs(physics.choose_start(options), options[0])

    def test_never_suggests_the_night(self) -> None:
        # Fastest from 3:00 to 8:00, but nobody gets up for that
        options = self._options({0: 5.0, 7: 40.0, 12: 5.0})
        self.assertEqual(options[1].start.hour, 21)

    def test_avoids_rain(self) -> None:
        rates = {0: 5.0, 13: 30.0}
        dry_day = self._options(rates)[1].start
        # Showers now and at noon
        (after_rain,) = self._options(rates, rain=(0, 16))
        self.assertEqual(after_rain.start, dry_day + timedelta(hours=4))
        # A roof keeps them off
        covered = self._options(
            rates, rain=(0, 16), zone_type=const.ZONE_TYPE_OUTDOOR_COVERED
        )
        self.assertEqual([option.wait_hours > 0 for option in covered], [False, True])
        self.assertEqual(covered[1].start, dry_day)
        self.assertEqual(self._options(rates, rain=tuple(range(48))), [])
        self.assertIsNone(physics.choose_start([]))

    def test_has_to_be_dry_before_the_forecast_ends(self) -> None:
        rates = {0: 5.0, 13: 30.0}
        self.assertEqual(self._options(rates, known_hours=17)[1].start.hour, 9)
        self.assertEqual(self._options(rates, known_hours=15)[1].start.hour, 21)
        self.assertEqual(len(self._options(rates, known_hours=14)), 1)
        # Without a forecast only now is known
        (now,) = self._options(rates, known_hours=0)
        self.assertEqual(now.wait_hours, 0.0)
        # In a zone where nothing dries, not even that
        self.assertEqual(
            self._options(rates, known_hours=0, hours_now=const.MAX_ESTIMATE_HOURS), []
        )

    def test_counts_what_the_load_adds_to_the_room(self) -> None:
        plain = self._options({0: 5.0, 13: 10.0}, zone_type=const.ZONE_TYPE_INDOOR)[1]
        slower = self._options(
            {0: 5.0, 13: 10.0}, zone_type=const.ZONE_TYPE_INDOOR, slowdown=(0.5,) * 48
        )[1]
        self.assertAlmostEqual(slower.drying_hours, plain.drying_hours * 2)


if __name__ == "__main__":
    unittest.main()
