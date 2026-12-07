"""planner.py: slot placement around classes, events and your own lines; meal picks; hall closures; workouts."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import planner  # noqa: E402

TUE, WED, SAT, THANKSGIVING = dt.date(2026, 11, 10), dt.date(2026, 11, 11), dt.date(2026, 11, 14), dt.date(2026, 11, 26)
COURSES = {"semester": {"start": "2026-08-31", "end": "2026-12-21", "classes_end": "2026-12-11",
                        "breaks": [{"name": "Thanksgiving recess", "from": "2026-11-25", "to": "2026-11-29"}]},
           "courses": [{"name": "Course A", "tag": "course-a", "meeting_days": ["Tue", "Thu"], "time": "11:00-12:15"},
                       {"name": "Course B", "tag": "course-b", "meeting_days": ["Tue", "Thu"], "time": "12:30-13:45"},
                       {"name": "Course C", "tag": "course-c", "meeting_days": ["Tue", "Thu"], "time": "17:00-18:15"},
                       {"name": "Course D", "tag": "course-d", "meeting_days": ["Mon", "Wed", "Fri"], "time": "13:00-13:50"}]}
GOALS = {
    "targets": {"kcal": 2500.0, "protein": 130.0, "fat": 75.0, "carbs": 326.0},
    "gym": {"windows": {"weekday": "06:00-06:50", "Sat": "08:00-09:00", "Sun": "10:00-11:00", "break": "10:00-11:00"}},
    "day": {"bp_am": "05:40", "bp_pm": "21:00", "weekday_morning": [
        {"from": "06:55", "to": "07:45", "what": "shower, get ready", "tag": "#act/wellness/getting-ready"},
        {"from": "07:55", "to": "08:40", "what": "breakfast", "tag": "#act/meal"}]},
    "dining": {"meal_minutes": 45, "hours": {"weekday": "07:00-21:00", "Sat": "10:00-21:00", "Sun": "10:00-21:00"},
               "periods": {"weekday": {"Breakfast": "07:00-11:00", "Lunch": "11:00-16:00", "Dinner": "16:00-21:00"},
                           "weekend": {"Brunch": "10:00-16:00", "Dinner": "16:00-21:00"}},
               "slots": {"weekday": {"lunch": "11:00-15:00", "lunch_at": "12:00", "dinner": "17:00-20:00", "dinner_at": "18:00",
                                     "snack": "15:00-16:30", "snack_at": "15:30", "late_snack": "19:45-20:30"},
                         "weekend": {"pre_gym": {"Sat": "07:35", "Sun": "09:30"}, "brunch": {"Sat": "10:00", "Sun": "11:15"},
                                     "lunch": "13:30-15:30", "lunch_at": "14:30", "dinner": "17:30-20:00", "dinner_at": "18:30"}},
               "split": {"breakfast": 0.25, "brunch": 0.32, "lunch": 0.3, "dinner": 0.3, "snack": 0.15, "pre-gym": 0.08},
               "protein_per_meal": 35,
               "snacks": [{"name": "protein shake", "kcal": 160, "p": 30, "c": 6, "f": 3},
                          {"name": "Greek yogurt + banana", "kcal": 220, "p": 16, "c": 38, "f": 2}],
               "fallback": [{"name": "rice bowl", "kcal": 750, "p": 45, "c": 85, "f": 22}],
               "closures": [{"from": "2026-11-24 15:00", "to": "2026-11-29 16:00", "why": "Thanksgiving"}]},
}
PROG = {"split_from": "2026-11-09", "deload_every": 6, "sets": 3, "reps": [8, 12], "increments": {"dumbbell": 5},
        "rotation": {"split": {"Mon": "upper_a", "Tue": "upper_a", "Wed": "upper_a", "Thu": "upper_a", "Fri": "upper_a", "Sat": "upper_a", "Sun": "walk"}},
        "exercises": {"db_bench": {"name": "Dumbbell Bench Press", "garmin": ["BENCH_PRESS", "DUMBBELL_BENCH_PRESS"], "kind": "dumbbell"},
                      "plank": {"name": "Plank", "garmin": ["PLANK", "PLANK"], "kind": "hold", "hold_s": 40}},
        "sessions": {"upper_a": {"name": "Upper A", "blocks": [["db_bench", "plank"]]}, "walk": {"name": "Rest day walk", "rest": True, "minutes": 30}}}


def food(meal_names):
    """A menu (dining.compact shape) with the same handful of items in every meal."""
    items = [
        {"station": "Grill", "name": "Grilled Chicken Breast", "rec": "1*1", "role": "protein", "serving": "1 each", "kcal": 230, "p": 30, "c": 2, "f": 9},
        {"station": "Grill", "name": "Tofu", "rec": "2*1", "role": "protein", "serving": "4 oz", "kcal": 150, "p": 14, "c": 4, "f": 8},
        {"station": "Sides", "name": "Jasmine Rice", "rec": "3*1", "role": "starch", "serving": "4 oz", "kcal": 200, "p": 4, "c": 44, "f": 0},
        {"station": "Sides", "name": "Steamed Broccoli", "rec": "4*1", "role": "veg", "serving": "3 oz", "kcal": 30, "p": 3, "c": 6, "f": 0},
        {"station": "Deli", "name": "Greek Yogurt", "rec": "5*1", "role": "extra", "serving": "6 oz", "kcal": 120, "p": 15, "c": 8, "f": 0},
    ]
    return {m: {"items": items, "excluded": []} for m in meal_names}


def span(plan, id_):
    x = next(m for m in plan["meals"] + plan["blocks"] if m["id"] == id_)
    return planner.tmin(x["start"]), planner.tmin(x["end"])


class Draft(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = planner.PLANS
        planner.PLANS = Path(self.tmp.name)  # recent_names() reads earlier plans

    def tearDown(self):
        planner.PLANS = self.old
        self.tmp.cleanup()

    def draft(self, day, lines=(), events=(), menu=None):
        b = planner.busy(day, COURSES, lines=list(lines), events=list(events))
        return planner.draft(day, GOALS, prog=PROG, cfm=COURSES, menu=menu if menu is not None else food(["Breakfast", "Lunch", "Dinner", "Brunch"]),
                             busy_=b, sets={})

    def test_tuesday_meals_avoid_classes_with_walking_time(self):
        p = self.draft(TUE)
        classes = [(11 * 60, 12 * 60 + 15), (12 * 60 + 30, 13 * 60 + 45), (17 * 60, 18 * 60 + 15)]
        for id_ in ("breakfast", "lunch", "snack-1", "dinner"):
            s, e = span(p, id_)
            for cs, ce in classes:
                self.assertFalse(s < ce + 15 and cs - 15 < e, f"{id_} {s}-{e} overlaps a class")
        self.assertEqual(span(p, "lunch"), (14 * 60, 14 * 60 + 45))
        self.assertGreaterEqual(span(p, "dinner")[0], 18 * 60 + 30)
        self.assertLessEqual(span(p, "dinner")[1], 20 * 60)
        self.assertEqual(p["workout"]["start"], "06:00")
        self.assertEqual(span(p, "breakfast"), (7 * 60 + 55, 8 * 60 + 40))

    def test_his_own_line_moves_lunch_but_not_breakfast(self):
        p = self.draft(WED, lines=["- [ ] 07:30 - 12:40 Study session #act/study"])
        self.assertEqual(span(p, "breakfast"), (7 * 60 + 55, 8 * 60 + 40))
        self.assertGreaterEqual(span(p, "lunch")[0], 14 * 60 + 5)  # after the own block and Course D 13:00 + 15

    def test_calendar_event_blocks_time(self):
        ev = {"start": dt.datetime(2026, 11, 11, 11, 0), "end": dt.datetime(2026, 11, 11, 12, 0), "summary": "Group Meeting"}
        p = self.draft(WED, events=[ev])
        s, e = span(p, "lunch")
        self.assertFalse(s < 12 * 60 + 10 and 10 * 60 + 50 < e)

    def test_weekend_pre_gym_and_brunch(self):
        p = self.draft(SAT)
        self.assertEqual(span(p, "pre-gym"), (7 * 60 + 35, 7 * 60 + 50))
        self.assertEqual(span(p, "brunch")[0], 10 * 60)
        self.assertNotIn("note", next(m for m in p["meals"] if m["id"] == "pre-gym"))  # no note is made up for it
        self.assertEqual(p["workout"]["start"], "08:00")

    def test_closed_hall_falls_back(self):
        p = self.draft(THANKSGIVING)
        self.assertTrue(all(m["where"] == "off-campus" for m in p["meals"] if m["slot"] != "snack"))
        self.assertTrue(any("break week" in x for x in p["problems"]))

    def test_empty_menu_falls_back(self):
        p = self.draft(TUE, menu={})
        self.assertTrue(all(m["where"] in ("off-campus", "packed", "home") for m in p["meals"]))

    def test_targets_and_rest_day(self):
        p = self.draft(TUE)
        tot = planner.totals(p)
        t = GOALS["targets"]
        self.assertGreaterEqual(tot["p"], t["protein"] - 10)
        self.assertLess(abs(tot["kcal"] - t["kcal"]), 400)
        sun = self.draft(dt.date(2026, 11, 15))
        self.assertTrue(sun["workout"]["rest"])
        self.assertEqual(sun["targets"]["kcal"], t["kcal"] - 250)  # rest_day_cut_kcal's default

    def test_phone_blocks_cover_the_day(self):
        b = {x["id"]: x for x in planner.phone_blocks(self.draft(TUE))}
        self.assertTrue({"gym", "breakfast", "lunch", "snack-1", "dinner", "bp-am", "bp-pm", "ready"} <= set(b))
        self.assertTrue(b["gym"]["summary"].startswith("🏋 Gym — "))
        self.assertIn("(packed)", b["snack-1"]["summary"])
        self.assertTrue(all(re_hm(x["start"]) and re_hm(x["end"]) for x in b.values()))


def re_hm(s):
    import re
    return re.fullmatch(r"\d\d:\d\d", s)


class Picks(unittest.TestCase):
    def test_pick_meal_hits_protein_with_few_stations(self):
        menu = food(["Lunch"])["Lunch"]["items"]
        picks = planner.pick_meal(menu, 720, 35, seed="x")
        self.assertGreaterEqual(sum(p["p"] for p in picks), 32)
        self.assertLessEqual(len({p["station"] for p in picks}), 3)
        self.assertEqual(picks, planner.pick_meal(menu, 720, 35, seed="x"))

    def test_recent_items_are_avoided_when_there_is_a_choice(self):
        menu = food(["Lunch"])["Lunch"]["items"]
        first = {p["name"] for p in planner.pick_meal(menu, 600, 30, seed="a")}
        again = {p["name"] for p in planner.pick_meal(menu, 600, 30, recent=first, seed="a")}
        self.assertNotEqual(first, again)


class Training(unittest.TestCase):
    def test_week_numbers_and_deload(self):
        self.assertEqual(planner.week_no(dt.date(2026, 11, 8), PROG), 0)
        self.assertEqual(planner.week_no(dt.date(2026, 11, 9), PROG), 1)
        w = planner.workout(dt.date(2026, 12, 14), PROG, (360, 410), {})
        self.assertTrue(w["deload"])
        self.assertEqual(w["exercises"][0]["sets"], 2)

    def test_double_progression(self):
        ex = PROG["exercises"]["db_bench"]
        kg = 25 * planner.LB
        self.assertEqual(planner.next_load(ex, PROG, [{"reps": 12, "kg": kg}] * 3)[0], 30)
        lb, cue = planner.next_load(ex, PROG, [{"reps": 10, "kg": kg}, {"reps": 9, "kg": kg}])
        self.assertEqual((lb, cue.split(" (")[0]), (25, "aim 10+ reps"))
        self.assertEqual(planner.next_load(ex, PROG, None), (None, "find a weight with 3 reps left"))

    def test_yaml_sexagesimal_times(self):
        self.assertEqual(planner.tmin(750), 12 * 60 + 30)
        self.assertEqual(planner.tmin("07:55"), 475)


if __name__ == "__main__":
    unittest.main()


class SleepWindow(unittest.TestCase):
    """sleep_blocks: wake = first fixed thing − prep (gym or class/event), bed from tomorrow's wake."""
    G = {**GOALS, "sleep": {"target_h": 7, "latency_min": 30, "prep_min": 30, "earliest_wake": "05:00", "latest_wake": "08:00",
                            "bed_earliest": "21:00", "bed_latest": "23:30", "wake_fade": 30, "bed_fade": 20}}

    def ids(self, day, b=(), b_next=()):
        blocks, notes = planner.sleep_blocks(day, self.G, COURSES, list(b), list(b_next))
        return {x["id"]: (x["start"], x["end"]) for x in blocks}, notes

    def test_weekday_gym(self):
        got, _ = self.ids(TUE)
        self.assertEqual(got["wake"], ("05:00", "05:30"))      # sunrise ends at the wake time
        self.assertEqual(got["wind-down"], ("22:00", "22:20"))  # Wed 05:30 − 7 h − 30 min

    def test_saturday_gym_later(self):
        got, notes = self.ids(SAT)
        self.assertEqual(got["wake"], ("07:00", "07:30"))
        self.assertEqual(got["wind-down"][0], "23:30")          # Sun 08:00 wake → 00:30, clamped to bed_latest
        self.assertTrue(any("clamped" in n for n in notes))

    def test_class_over_gym_moves_wake(self):
        early = [{"s": 6 * 60 + 15, "e": 7 * 60 + 30, "what": "exam", "kind": "event"}]
        got, _ = self.ids(TUE, early)
        self.assertEqual(got["wake"][1], "05:45")               # gym skipped by the clash; exam at 06:15 − 30

    def test_nothing_fixed_uses_latest(self):
        g = {**self.G, "gym": {"windows": {}}}
        blocks, notes = planner.sleep_blocks(TUE, g, COURSES, [], [])
        self.assertEqual(blocks[0]["end"], "08:00")
        self.assertIn("latest_wake", notes[0])


class LightsOut(unittest.TestCase):
    """wake_after + bed_moved: the wake once you are actually in bed, written into both nights' plans."""
    G = SleepWindow.G

    def test_late_night_keeps_the_schedules_wake_and_names_the_shortfall(self):
        w, why = planner.wake_after(dt.datetime(2026, 11, 9, 23, 40), TUE, self.G, COURSES, [])
        self.assertEqual(w, dt.datetime(2026, 11, 10, 5, 30))  # gym 06:00 − 30 still binds
        self.assertIn("5.8 h", why)
        self.assertIn("1.2 h short", why)

    def test_early_night_caps_at_max_h(self):
        w, why = planner.wake_after(dt.datetime(2026, 11, 13, 21, 0), SAT, self.G, COURSES, [])
        self.assertEqual(w, dt.datetime(2026, 11, 14, 6, 0))  # Sat gym allows 07:30; 9 h after 21:00 comes first
        self.assertIn("9 h after", why)

    def test_bed_moved_records_both_plans_and_keeps_the_plan_once(self):
        night = {"blocks": [{"id": "wind-down", "start": "22:00", "end": "22:20", "tag": "sleep"}]}
        morning = {"blocks": [{"id": "wake", "start": "05:00", "end": "05:30", "tag": "sleep"}]}
        at = dt.datetime(2026, 11, 9, 22, 41)
        planner.bed_moved(night, morning, at, dt.datetime(2026, 11, 10, 5, 30), "why", self.G)
        self.assertEqual(night["sleep_plan"], {"bed": "2026-11-09T22:00", "wake": "2026-11-10T05:30"})
        self.assertEqual(night["slept"], {"lights_out": "2026-11-09T22:41"})
        self.assertEqual((night["blocks"][0]["start"], night["blocks"][0]["end"]), ("22:41", "23:01"))
        self.assertEqual(morning["blocks"][0]["by"], "lights-out")
        planner.bed_moved(night, morning, at.replace(hour=23), dt.datetime(2026, 11, 10, 5, 30), "why", self.G)
        self.assertEqual(night["sleep_plan"]["bed"], "2026-11-09T22:00")  # the plan as it stood, not the first lights-out
        self.assertEqual(night["slept"]["lights_out"], "2026-11-09T23:41")

    def test_after_midnight_leaves_the_wind_down_block(self):
        night = {"blocks": [{"id": "wind-down", "start": "22:00", "end": "22:20", "tag": "sleep"}]}
        morning = {"blocks": []}
        planner.bed_moved(night, morning, dt.datetime(2026, 11, 10, 0, 30), dt.datetime(2026, 11, 10, 5, 30), "why", self.G)
        self.assertEqual(night["blocks"][0]["start"], "22:00")
        self.assertEqual(night["slept"]["lights_out"], "2026-11-10T00:30")
        self.assertEqual(morning["blocks"][0]["end"], "05:30")
