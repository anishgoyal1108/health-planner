"""Packed snacks → the grocery list, the packing note, and snacks kept once bought for."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import planner  # noqa: E402

G = {"dining": {"snacks": [
        {"name": "Greek yogurt + granola", "kcal": 330, "p": 20, "buy": [{"item": "Greek yogurt cup", "qty": 1, "cold": True},
                                                                         {"item": "granola", "qty": 0.5, "unit": "cup", "pack": 6, "pack_name": "bag of granola", "keeps": True}]},
        {"name": "protein shake (vanilla)", "kcal": 160, "p": 30, "buy": [{"item": "protein shake", "qty": 1, "pack": 12, "pack_name": "case of 12 shakes", "keeps": True}]},
        {"name": "PB sandwich + banana", "kcal": 450, "p": 15, "buy": [{"item": "bread", "qty": 2, "unit": "slice", "pack": 20, "pack_name": "loaf"},
                                                                       {"item": "banana", "qty": 1}]}]}}
MON = dt.date(2026, 11, 9)


def plan(snacks, where="packed"):
    return {"generator": "health", "type": "health-plan", "meals": [
        {"id": f"snack-{i + 1}", "slot": "snack", "start": "15:30", "end": "15:45", "where": where, "picks": [{"name": n, "servings": 1, "kcal": 1, "p": 1}]}
        for i, n in enumerate(snacks)] + [{"id": "lunch", "slot": "lunch", "start": "12:00", "end": "12:45", "where": planner.HALL,
                                           "picks": [{"name": "Chicken", "rec": "1*1", "servings": 1}]}]}


def text_of(lst):
    return " ".join(r["item"] for r in lst["items"])


class Groceries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = planner.PLANS
        planner.PLANS = Path(self.tmp.name)

    def tearDown(self):
        planner.PLANS = self.old
        self.tmp.cleanup()

    def write(self, day, p):
        planner.write_plan(day, p)

    def test_list_sums_the_snacks(self):
        self.write(MON, plan(["Greek yogurt + granola"]))
        self.write(MON + dt.timedelta(days=1), plan(["Greek yogurt + granola", "Mystery bar"]))
        self.write(MON + dt.timedelta(days=5), plan(["protein shake (grab-and-go)"], where="home"))
        days = [MON + dt.timedelta(days=i) for i in range(7)]
        lst = planner.groceries(days, G)
        rows = {r["item"]: r for r in lst["items"]}
        self.assertEqual(rows["Greek yogurt cup"]["qty"], 2)
        self.assertEqual((rows["granola"]["qty"], rows["granola"]["packs"]), (1, 1))
        self.assertEqual(rows["protein shake"]["qty"], 1)  # an older plan's name variant still matches
        self.assertNotIn("Alani Nu", text_of(lst))
        self.assertEqual(lst["unknown"], ["Mystery bar"])
        text = planner.grocery_text(days, lst)
        self.assertIn("- 2 Greek yogurt cups: for Mon 9, Tue 10 (2 used)", text)
        self.assertIn("- 1 bag of granola: for Mon 9, Tue 10 (1 cup used; 5 cups left over, it keeps for next week)", text)
        self.assertIn("- Tue 10: 15:30 Greek yogurt + granola; 15:30 Mystery bar", text)
        self.assertNotIn("🧊", text)
        self.assertNotIn("→", text)
        self.assertNotIn("Chicken", text)
        self.assertIn("**2 Greek yogurt cups**", planner.grocery_text(days, lst, md=True))

    def test_stock_carries_over(self):
        for i in range(2):
            self.write(MON + dt.timedelta(days=i), plan(["protein shake (vanilla)"]))
        days = [MON + dt.timedelta(days=i) for i in range(7)]
        lst = planner.groceries(days, G, {"protein shake": 10})
        row = lst["items"][0]
        self.assertEqual((row["packs"], row["have"], row["left"]), (0, 2, 8))
        text = planner.grocery_text(days, lst)
        self.assertIn("- nothing to buy", text)
        self.assertIn("Already at home:\n- protein shake: for Mon 9, Tue 10 (2 used; 2 already at home; 8 left over", text)

    def test_one_use_snacks_are_swapped(self):
        self.write(MON, plan(["Greek yogurt + granola"]))
        self.write(MON + dt.timedelta(days=1), plan(["Greek yogurt + granola"]))
        self.write(MON + dt.timedelta(days=2), plan(["PB sandwich + banana"]))
        days = [MON + dt.timedelta(days=i) for i in range(3)]
        self.assertEqual([d for d, _ in planner.consolidate(days, G)], [MON + dt.timedelta(days=2)])
        self.assertEqual(planner.read_plan(days[2])["meals"][0]["picks"][0]["name"], "Greek yogurt + granola")
        self.assertNotIn("banana", text_of(planner.groceries(days, G)))

    def test_pack_note(self):
        self.assertEqual(planner.pack_note(plan(["Greek yogurt + granola"]), G), " · 🎒 pack: Greek yogurt + granola + the ice pack")
        self.assertEqual(planner.pack_note(plan(["protein shake (vanilla)"], where="home"), G), "")


if __name__ == "__main__":
    unittest.main()
