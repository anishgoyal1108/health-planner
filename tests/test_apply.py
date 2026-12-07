"""planner.validate: picks re-checked against the menu and the filters, snacks replaced when they fail."""
import datetime as dt
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import planner  # noqa: E402

DAY = dt.date(2026, 11, 10)
class Validate(unittest.TestCase):
    def test_bad_picks_dropped_and_numbers_recomputed(self):
        menu = {"Breakfast": [{"name": "Scrambled Eggs", "rec": "1*1", "station": "Eggs", "kcal": 192, "p": 15, "c": 1, "f": 14, "label": True,
                               "ingredients": "Eggs", "icons": []},
                              {"name": "Diced Ham", "rec": "9*1", "station": "Eggs", "kcal": 60, "p": 9, "label": True,
                               "ingredients": "Ham", "icons": ["Contains pork"]}]}
        plan = {"meals": [{"id": "breakfast", "start": "07:55", "end": "08:40", "where": planner.HALL,
                           "picks": [{"name": "Scrambled Eggs", "rec": "1*1", "servings": 2, "kcal": 9999, "p": 999},
                                     {"name": "Diced Ham", "rec": "9*1"}, {"name": "Made up", "rec": "7*7"},
                                     {"name": "protein shake", "kcal": 160, "p": 30}]}]}
        g = {"dining": {"hours": {"weekday": "07:00-21:00"}}}
        probs = planner.validate(DAY, plan, g, menu=menu)
        picks = plan["meals"][0]["picks"]
        self.assertEqual([p["name"] for p in picks], ["Scrambled Eggs", "protein shake"])
        self.assertEqual((picks[0]["kcal"], picks[0]["p"]), (384, 30))
        self.assertTrue(any("Diced Ham (pork icon)" in x for x in probs))
        self.assertTrue(any("not on the" in x for x in probs))

    def test_a_milk_snack_is_replaced(self):
        plan = {"meals": [{"id": "snack-1", "slot": "snack", "start": "15:30", "end": "15:45", "where": "grab-and-go",
                           "picks": [{"name": "milk (2 cups) + granola bar", "kcal": 420, "p": 20}]}]}
        g = {"dining": {"hours": {"weekday": "07:00-21:00"}, "snacks": [{"name": "milk", "kcal": 300, "p": 16},
                                                                        {"name": "Greek yogurt + granola", "kcal": 330, "p": 20, "c": 45, "f": 8}]}}
        probs = planner.validate(DAY, plan, g, menu={})
        self.assertEqual([p["name"] for p in plan["meals"][0]["picks"]], ["Greek yogurt + granola"])
        self.assertTrue(any("milk drink" in x for x in probs))


if __name__ == "__main__":
    unittest.main()
