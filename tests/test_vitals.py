"""BP parsing (common.bp_keys), daily-metrics-sync's raw extras, the water schedule, the Garmin workout payload."""
import datetime as dt
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import garmin_push  # noqa: E402
import health  # noqa: E402
from common import bp_keys  # noqa: E402

READINGS = {"measurementSummaries": [{"measurements": [
    {"systolic": 120, "diastolic": 80, "pulse": 60, "measurementTimestampLocal": "2026-11-05T06:41:00.0"},
    {"systolic": 124, "diastolic": 82, "pulse": 62, "measurementTimestampLocal": "2026-11-05T06:43:00.0"},
    {"systolic": 126, "diastolic": 84, "pulse": 70, "measurementTimestampLocal": "2026-11-05T21:02:00.0"}]}]}


class BloodPressure(unittest.TestCase):
    def test_slots_are_averaged(self):
        self.assertEqual(bp_keys(READINGS), {"2026-11-05": {"bp_sys_am": 122, "bp_dia_am": 81, "bp_pulse_am": 61,
                                                            "bp_sys_pm": 126, "bp_dia_pm": 84, "bp_pulse_pm": 70}})

    def test_empty(self):
        self.assertEqual(bp_keys({"measurementSummaries": [], "categoryStats": None}), {})


class Water(unittest.TestCase):
    def test_front_loaded_schedule(self):
        lo, hi = 7 * 60, 20 * 60 + 30
        self.assertEqual(health.water_expected(lo, lo, hi, 0.85), 0)
        self.assertAlmostEqual(health.water_expected(18 * 60, lo, hi, 0.85), 0.85)
        self.assertEqual(health.water_expected(hi, lo, hi, 0.85), 1.0)
        self.assertLess(health.water_expected(12 * 60, lo, hi, 0.85), 0.85 * 5 / 11 + 1e-9)


class GarminPayload(unittest.TestCase):
    def test_supersets_holds_and_loads(self):
        w = {"name": "Upper A", "start": "06:00", "end": "06:50", "focus": "x", "exercises": [
            {"id": "db_bench", "sets": 3, "reps": "8-12", "lb": 25, "superset": "A1", "cue": "aim 10+ reps (last 9/9/8)"},
            {"id": "plank", "sets": 3, "hold_s": 40, "superset": "A2"}]}
        p = garmin_push.payload("H · Upper A · 11-10", w, {"db_bench": ["BENCH_PRESS", "DUMBBELL_BENCH_PRESS"], "plank": ["PLANK", "PLANK"]})
        steps = p["workoutSegments"][0]["workoutSteps"]
        self.assertEqual(p["sportType"]["sportTypeKey"], "strength_training")
        self.assertEqual(p["estimatedDurationInSecs"], 3000)
        rep = next(s for s in steps if s["type"] == "RepeatGroupDTO")
        bench, rest, plank, _ = rep["workoutSteps"]
        self.assertEqual((rep["numberOfIterations"], bench["exerciseName"], bench["endConditionValue"]), (3, "DUMBBELL_BENCH_PRESS", 10.0))
        self.assertAlmostEqual(bench["weightValue"], 25 * 453.59237, places=0)
        self.assertEqual((plank["endCondition"]["conditionTypeKey"], plank["endConditionValue"]), ("time", 40.0))
        self.assertEqual(rest["endConditionValue"], 30.0)
        orders = []

        def walk(xs):
            for s in xs:
                orders.append(s["stepOrder"])
                walk(s.get("workoutSteps") or [])
        walk(steps)
        self.assertEqual(len(orders), len(set(orders)))

    def test_cardio_gets_a_zone_target(self):
        p = garmin_push.payload("H · Z2", {"start": "06:00", "end": "06:50", "cardio": {"minutes": 35, "zone": 2}, "mobility": 10}, {})
        self.assertEqual(p["sportType"]["sportTypeKey"], "cardio_training")
        z = [s for s in p["workoutSegments"][0]["workoutSteps"] if s.get("zoneNumber")]
        self.assertEqual((z[0]["zoneNumber"], z[0]["endConditionValue"]), (2, 1800.0))


if __name__ == "__main__":
    unittest.main()
