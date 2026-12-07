"""gcal.sync_day against a fake Calendar API: insert, patch, delete, duplicates, no-op; the Health feed guard."""
import datetime as dt
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import gcal  # noqa: E402
import planner  # noqa: E402
import schedule  # noqa: E402

DAY = dt.date(2026, 11, 10)


class FakeCalendar:
    def __init__(self):
        self.events, self.n, self.calls = {}, 0, []

    def __call__(self, method, path, params=None, body=None):
        self.calls.append(method)
        if method == "GET":
            want = params["privateExtendedProperty"].split("=", 1)[1]
            return {"items": [e for e in self.events.values() if e["extendedProperties"]["private"]["health_date"] == want]}
        if method == "POST":
            self.n += 1
            self.events[str(self.n)] = {**json.loads(json.dumps(body)), "id": str(self.n)}
        elif method == "PATCH":
            self.events[path.rsplit("/", 1)[1]].update(json.loads(json.dumps(body)))
        elif method == "DELETE":
            del self.events[path.rsplit("/", 1)[1]]


BLOCKS = [{"id": "gym", "start": "06:00", "end": "06:50", "summary": "🏋 Gym — Upper A", "description": "A1 …"},
          {"id": "lunch", "start": "14:00", "end": "14:45", "summary": "🍽 Lunch", "description": "• Chicken"}]


def sync(api, blocks, seen=None, keep=()):
    return gcal.sync_day("cal", DAY, blocks, seen, keep, api=api)


def phone_edit(api, hid, start=None, end=None):
    """What the Google Calendar app does: change an event's time (local, with the zone's offset)."""
    from zoneinfo import ZoneInfo
    at = lambda hm: dt.datetime.fromisoformat(f"{DAY}T{hm}:00").replace(tzinfo=ZoneInfo(gcal.TZ)).isoformat()  # noqa: E731
    e = next(e for e in api.events.values() if e["extendedProperties"]["private"]["health_id"] == hid)
    e["start"], e["end"] = {"dateTime": at(start)}, {"dateTime": at(end)}


class Sync(unittest.TestCase):
    def test_plan_changes_go_to_the_calendar(self):
        api = FakeCalendar()
        r = sync(api, BLOCKS)
        self.assertEqual(r["changed"], ["+gym", "+lunch"])
        api.calls.clear()
        r = sync(api, BLOCKS, r["seen"])
        self.assertEqual((r["changed"], api.calls), ([], ["GET"]))
        steered = [BLOCKS[0], {**BLOCKS[1], "start": "14:15", "end": "15:00"}]
        r = sync(api, steered, r["seen"])
        self.assertEqual((r["changed"], r["moved"]), (["~lunch"], {}))
        r = sync(api, steered[:1], r["seen"])
        self.assertEqual(r["changed"], ["-lunch"])
        self.assertEqual(len(api.events), 1)

    def test_a_move_on_the_phone_is_adopted(self):
        api = FakeCalendar()
        seen = sync(api, BLOCKS)["seen"]
        phone_edit(api, "lunch", "13:00", "13:45")
        r = sync(api, BLOCKS, seen)
        self.assertEqual(r["moved"], {"lunch": ("13:00", "13:45")})
        self.assertEqual(r["seen"]["lunch"], "13:00-13:45")
        self.assertNotIn("~lunch", r["changed"])  # not pushed back to the old time

    def test_a_delete_on_the_phone_skips_the_block(self):
        api = FakeCalendar()
        seen = sync(api, BLOCKS)["seen"]
        eid = next(k for k, e in api.events.items() if e["extendedProperties"]["private"]["health_id"] == "lunch")
        del api.events[eid]
        r = sync(api, BLOCKS, seen)
        self.assertEqual(r["deleted"], ["lunch"])
        self.assertNotIn("+lunch", r["changed"])
        r = sync(api, BLOCKS[:1], r["seen"], keep=("lunch",))  # the plan dropped it: stays gone
        self.assertEqual(r["changed"], [])

    def test_other_days_and_duplicates(self):
        api = FakeCalendar()
        gcal.sync_day("cal", DAY + dt.timedelta(days=1), BLOCKS, api=api)
        seen = sync(api, BLOCKS)["seen"]
        api("POST", "/x", None, gcal.event(DAY, BLOCKS[0]))  # an interrupted earlier run left a second gym
        self.assertEqual(sync(api, BLOCKS, seen)["changed"], [])
        self.assertEqual(len(api.events), 4)


class PhoneBlocks(unittest.TestCase):
    def test_dropped_left_out_and_times_normalised(self):
        plan = {"workout": {"name": "Upper A", "start": "06:00", "end": "06:50", "exercises": [{"name": "Bench", "sets": 3, "reps": "8-12", "lb": 25, "superset": "A1"}]},
                "meals": [{"id": "lunch", "slot": "lunch", "start": 840, "end": 885, "where": planner.HALL, "picks": [{"name": "Chicken", "kcal": 230, "p": 30, "servings": 2}]},
                          {"id": "dinner", "slot": "dinner", "start": "18:30", "end": "19:15", "picks": []}],
                "blocks": [{"id": "bp-pm", "start": "21:00", "end": "21:05", "text": "🩺 BP"}], "dropped": ["dinner"]}
        b = {x["id"]: x for x in planner.phone_blocks(plan)}
        self.assertEqual(set(b), {"gym", "lunch", "bp-pm"})
        self.assertEqual((b["lunch"]["start"], b["lunch"]["end"]), ("14:00", "14:45"))
        self.assertIn("@ 25 lb", b["gym"]["description"])
        self.assertIn("Chicken ×2", b["lunch"]["description"])


class Guard(unittest.TestCase):
    def test_health_feed_is_never_read(self):
        cfg = schedule.PLANNER_CFG
        try:
            import tempfile
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                json.dump({"icals": [{"name": "Health", "url": "x"}, {"name": "Personal", "url": "y"}]}, f)
            schedule.PLANNER_CFG = Path(f.name)
            ics = (f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Lunch\nDTSTART;TZID={schedule.TZ.key}:20261110T140000\n"
                   f"DTEND;TZID={schedule.TZ.key}:20261110T144500\nEND:VEVENT\nEND:VCALENDAR\n")
            seen = []
            evs = schedule.ics_events(DAY, expand=True, fetch=lambda u: seen.append(u) or ics)
            self.assertEqual(seen, ["y"])
            self.assertEqual(len(evs), 1)
        finally:
            schedule.PLANNER_CFG = cfg


if __name__ == "__main__":
    unittest.main()
