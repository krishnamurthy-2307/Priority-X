#!/usr/bin/env python3
"""Focused regression tests for PRIORITY-X classification and queue integration."""
import tempfile
import unittest
from pathlib import Path

from priority_x_sender import PriorityEngine


class PriorityEngineTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.engine = PriorityEngine(Path(self.tempdir.name) / "p0.json")

    def tearDown(self):
        self.tempdir.cleanup()

    def base(self, **updates):
        event = {
            "node_id": "TEST-NODE",
            "water_depth_cm": 3.0,
            "water_speed_mps": 1.9,
            "water_level_rise_5min_cm": 0.0,
            "sensor_last_sample_age_s": 0,
            "sensor_self_test_failed": False,
            "rainfall_24h_mm": 10.0,
            "continuous_rain_minutes": 0,
            "active_rain": False,
            "soil_saturation_pct": 40.0,
            "drainage_ratio": 0.5,
            "drain_blockage_pct": 10.0,
            "vulnerable_location": False,
            "worsening_water_conditions": False,
        }
        event.update(updates)
        return event

    def test_low_risk_combination_is_p2(self):
        result = self.engine.classify(self.base())
        self.assertEqual(result.priority, "P2")

    def test_heavy_rain_with_low_road_water_is_at_least_p1(self):
        result = self.engine.classify(self.base(rainfall_24h_mm=100.0))
        self.assertEqual(result.priority, "P1")
        self.assertIn("heavy_rainfall_64_5_to_115_5mm", result.reasons)

    def test_cumulative_critical_combination_escalates_p0(self):
        result = self.engine.classify(self.base(
            rainfall_24h_mm=150.0,
            continuous_rain_minutes=90,
            active_rain=True,
            soil_saturation_pct=90.0,
            drainage_ratio=2.2,
            drain_blockage_pct=80.0,
            vulnerable_location=True,
            worsening_water_conditions=True,
        ))
        self.assertEqual(result.priority, "P0")
        self.assertIn("prototype_critical_cumulative_environmental_risk", result.reasons)

    def test_depth_15cm_is_p0(self):
        result = self.engine.classify(self.base(water_depth_cm=15.0))
        self.assertEqual(result.priority, "P0")

    def test_rise_1_to_under_2_is_p1(self):
        result = self.engine.classify(self.base(water_level_rise_5min_cm=1.3))
        self.assertEqual(result.priority, "P1")
        self.assertIn("water_level_rise_1_to_under_2cm_per_5min", result.reasons)

    def test_rise_2_is_p0(self):
        result = self.engine.classify(self.base(water_level_rise_5min_cm=2.0))
        self.assertEqual(result.priority, "P0")

    def test_speed_alone_over_2_is_not_p0(self):
        result = self.engine.classify(self.base(water_speed_mps=2.1))
        self.assertEqual(result.priority, "P1")

    def test_confirmed_debris_flow_is_p0(self):
        result = self.engine.classify(self.base(dangerous_debris_flow_confirmed=True))
        self.assertEqual(result.priority, "P0")
        self.assertIn("dangerous_debris_flow_confirmed", result.reasons)

    def test_stale_sensor_is_p1(self):
        result = self.engine.classify(self.base(sensor_last_sample_age_s=121))
        self.assertEqual(result.priority, "P1")

    def test_add_event_classifies_once_and_returns_classification(self):
        item = self.engine.add_event(self.base())
        self.assertIsNotNone(item.classification)
        self.assertEqual(item.priority, item.classification.priority)
        self.assertEqual(len(self.engine.queue), 1)

    def test_p0_is_latched_until_resolved(self):
        first = self.engine.classify(self.base(water_depth_cm=15.0))
        self.assertEqual(first.priority, "P0")
        second = self.engine.classify(self.base(water_depth_cm=2.0))
        self.assertEqual(second.priority, "P0")
        self.assertIn("previous_p0_remains_active_until_resolved", second.reasons)
        self.assertTrue(self.engine.resolve_incident("TEST-NODE"))
        third = self.engine.classify(self.base(water_depth_cm=2.0))
        self.assertEqual(third.priority, "P2")


if __name__ == "__main__":
    unittest.main(verbosity=2)
