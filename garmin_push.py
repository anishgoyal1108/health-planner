#!/usr/bin/env python3
"""Planned sessions → Garmin Connect workouts scheduled on their day (they reach the watch on its next sync).

Run by push.py with the bridge's venv (`$GARMIN_PYTHON -I garmin_push.py < request.json`), on the bridge's
token store (GARMIN_TOKEN_DIR), holding both bridge locks so a token refresh never races the bridge's own runs.

Request: {"upsert": [{"date", "name", "garmin_id"?, "workout": <plan workout>, "garmin": {exercise id: [CATEGORY, NAME]}}],
          "delete": [workout ids], "cleanup_before": "YYYY-MM-DD",
          "food": [{"key", "date", "slot", "time", "name", "kcal", "c", "p", "f"}],   # planned meals → the food log
          "nutrition": ["YYYY-MM-DD"],                                              # → the day's food totals
          "tz": "Area/City"}                                                        # the zone meal times are in
Reply:   {"results": {date: {"garmin_id"} | {"error"}}, "deleted": [ids], "food": {key: "logged" | why not},
          "nutrition": {date: {calories, protein, carbs, fat, water_ml, water_goal_ml}}}

Workouts it owns are named `H · <session> · MM-DD`; `cleanup_before` deletes those dated earlier.
Strength sessions become superset repeat groups (reps + load per exercise, timed holds for planks); a
cardio session gets a zone-2 heart-rate step. The JSON is built by hand (garminconnect's typed builders
need pydantic, which the bridge's venv doesn't have) in the same shape those builders produce.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

DATA = Path(os.path.expanduser(os.environ.get("BRIDGE_DATA_DIR", "~/.local/share/garmin-intervals-bridge")))
TOKENS = Path(os.path.expanduser(os.environ.get("GARMIN_TOKEN_DIR", str(DATA / "tokens"))))
PREFIX = "H · "
LB = 0.45359237
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}
KG = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
STRENGTH = {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 5}
CARDIO = {"sportTypeId": 6, "sportTypeKey": "cardio_training", "displayOrder": 6}


def _cond(kind: str) -> dict:
    return {"time": {"conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True},
            "reps": {"conditionTypeId": 10, "conditionTypeKey": "reps", "displayOrder": 10, "displayable": True},
            "iterations": {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False}}[kind]


def _type(key: str) -> dict:
    ids = {"warmup": 1, "cooldown": 2, "interval": 3, "recovery": 4, "rest": 5, "repeat": 6, "other": 7}
    return {"stepTypeId": ids[key], "stepTypeKey": key, "displayOrder": ids[key]}


class Steps:
    def __init__(self):
        self.n = 0

    def step(self, kind: str, cond: str, value: float, **extra) -> dict:
        self.n += 1
        return {"type": "ExecutableStepDTO", "stepOrder": self.n, "stepType": _type(kind), "endCondition": _cond(cond),
                "endConditionValue": float(value), "targetType": extra.pop("targetType", NO_TARGET), **extra}

    def repeat(self, times: int, build) -> dict:
        self.n += 1
        me = {"type": "RepeatGroupDTO", "stepOrder": self.n, "stepType": _type("repeat"), "numberOfIterations": int(times),
              "endCondition": _cond("iterations"), "endConditionValue": float(times), "smartRepeat": False}
        me["workoutSteps"] = build()
        return me


def reps_target(e: dict) -> int:
    lo = int(re.match(r"(\d+)", str(e.get("reps") or "8"))[1])
    m = re.search(r"aim (\d+)", str(e.get("cue") or ""))
    return int(m[1]) if m else lo


def payload(name: str, w: dict, garmin: dict) -> dict:
    s, steps = Steps(), []
    rest = w.get("rest_s") or {"superset": 30, "round": 75}
    if w.get("cardio"):
        c = w["cardio"]
        steps.append(s.step("warmup", "time", 300))
        steps.append(s.step("interval", "time", max(5, int(c.get("minutes", 30)) - 5) * 60, zoneNumber=int(c.get("zone", 2)),
                            targetType={"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 1},
                            description=f"zone {c.get('zone', 2)}: {c.get('how', 'any machine')}"[:100]))
    else:
        steps.append(s.step("warmup", "time", 300, description="5 min warm-up"))
    groups: dict[str, list[dict]] = {}
    for e in w.get("exercises") or []:
        groups.setdefault(str(e.get("superset") or "Z")[0], []).append(e)
    for _, exs in sorted(groups.items()):
        def build(exs=exs):
            inner = []
            for k, e in enumerate(exs):
                cat, nm = (garmin.get(e.get("id")) or [None, None])[:2]
                extra = {"category": cat, "exerciseName": nm} if cat else {}
                if e.get("lb"):
                    extra |= {"weightValue": round(float(e["lb"]) * LB * 1000.0, 1), "weightUnit": dict(KG)}
                if e.get("hold_s"):
                    inner.append(s.step("interval", "time", int(e["hold_s"]), **extra))
                else:
                    inner.append(s.step("interval", "reps", reps_target(e), **extra))
                inner.append(s.step("rest", "time", rest["round"] if k == len(exs) - 1 else rest["superset"]))
            return inner
        steps.append(s.repeat(int(exs[0].get("sets") or 3), build))
    if w.get("mobility"):
        steps.append(s.step("other", "time", int(w["mobility"]) * 60, description="mobility"))
    steps.append(s.step("cooldown", "time", 300))
    sport = CARDIO if w.get("cardio") and not w.get("exercises") else STRENGTH
    try:
        mins = (dt.datetime.strptime(w["end"], "%H:%M") - dt.datetime.strptime(w["start"], "%H:%M")).seconds // 60
    except (KeyError, ValueError, TypeError):
        mins = 50
    return {"workoutName": name[:80], "description": str(w.get("focus") or "")[:200], "sportType": sport,
            "estimatedDurationInSecs": mins * 60,
            "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": steps}]}


SLOT = {"breakfast": "BREAKFAST", "brunch": "BREAKFAST", "lunch": "LUNCH", "dinner": "DINNER"}  # anything else: SNACKS
QUICK_ADD = "/nutrition-service/food/logs/quickAdd"  # Connect+ Quick Add, as the web app sends it (cf. ha-garmin)


def quick_add(api, f: dict, tz: str = "UTC") -> str:
    """Log one planned meal ({date, slot, time "HH:MM", name, kcal, c, p, f}) as a Quick Add in its Garmin meal slot,
    unless this entry is already there. Whatever you log yourself (a drink, an extra) simply adds to the day."""
    log = api.get_nutrition_daily_food_log(f["date"]) or {}
    want = SLOT.get(f["slot"], "SNACKS")
    detail = next((d for d in log.get("mealDetails") or [] if (d.get("meal") or {}).get("mealName") == want), None)
    if detail is None:
        return "no meal slot (set up nutrition in the Garmin Connect app)"
    if any(((x.get("foodMetaData") or {}).get("foodName") or x.get("name")) == f["name"] for x in detail.get("loggedFoods") or []):
        return "already logged"
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    local = datetime.fromisoformat(f"{f['date']}T{f['time']}:00").replace(tzinfo=ZoneInfo(tz))
    entry = {"name": f["name"][:60], "logId": None, "logTimestamp": local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
             "logSource": "GCW", "logCategory": "QUICK_ADD", "mealTime": f"{f['time']}:00", "mealId": (detail.get("meal") or {}).get("mealId"),
             "action": "ADD", "calories": str(int(f["kcal"])), "carbs": str(int(f["c"])), "protein": str(int(f["p"])), "fat": str(int(f["f"]))}
    api.client.put("connectapi", QUICK_ADD, json={"mealDate": f["date"], "quickAddItems": [entry]}, api=True)
    return "logged"


def locked():
    """Both bridge locks, waiting up to 2 min each (the bridge holds them for seconds)."""
    fds = []
    for scope in ("activities", "wellness"):
        fd = os.open(DATA / f".bridge-{scope}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        for _ in range(240):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.5)
        else:
            raise TimeoutError(f"bridge {scope} lock busy")
        fds.append(fd)
    return fds


def main() -> int:
    req = json.load(sys.stdin)
    from garminconnect import Garmin
    out = {"results": {}, "deleted": []}
    fds = locked()
    try:
        api = Garmin(retry_attempts=0)
        api.login(str(TOKENS))
        for d in req.get("delete") or []:
            try:
                api.delete_workout(int(d))
                out["deleted"].append(d)
            except Exception as e:  # already gone
                print(f"garmin_push: delete {d}: {e}", file=sys.stderr)
        for u in req.get("upsert") or []:
            try:
                body = payload(u["name"], u["workout"], u.get("garmin") or {})
                wid = u.get("garmin_id")
                if wid:
                    try:
                        api.update_workout(int(wid), body)  # keeps its id and its calendar entry
                        out["results"][u["date"]] = {"garmin_id": int(wid)}
                        continue
                    except Exception as e:
                        print(f"garmin_push: update {wid}: {e}; uploading a new one", file=sys.stderr)
                new = api.upload_workout(body)
                wid = new["workoutId"]
                api.schedule_workout(wid, u["date"])
                out["results"][u["date"]] = {"garmin_id": int(wid)}
            except Exception as e:
                out["results"][u["date"]] = {"error": f"{type(e).__name__}: {e}"[:300]}
        for f in req.get("food") or []:
            try:
                out.setdefault("food", {})[f["key"]] = quick_add(api, f, req.get("tz") or "UTC")
            except Exception as e:
                out.setdefault("food", {})[f["key"]] = f"error: {type(e).__name__}: {e}"[:300]
        for d in req.get("nutrition") or []:  # the day's food totals as logged so far (Intervals gets them after midnight)
            try:
                c = (api.get_nutrition_daily_food_log(d) or {}).get("dailyNutritionContent") or {}
                h = api.get_hydration_data(d) or {}
                out.setdefault("nutrition", {})[d] = {**{k: c.get(k) for k in ("calories", "protein", "carbs", "fat")},
                                                      "water_ml": h.get("valueInML"), "water_goal_ml": h.get("goalInML")}
            except Exception as e:
                print(f"garmin_push: nutrition {d}: {e}", file=sys.stderr)
        before = req.get("cleanup_before")
        if before:
            for w in api.get_workouts(0, 200) or []:
                m = re.match(re.escape(PREFIX) + r".* · (\d\d)-(\d\d)$", str(w.get("workoutName") or ""))
                if not m:
                    continue
                y = int(before[:4]) - (1 if int(m[1]) > int(before[5:7]) + 1 else 0)
                if f"{y}-{m[1]}-{m[2]}" < before:
                    try:
                        api.delete_workout(w["workoutId"])
                        out["deleted"].append(w["workoutId"])
                    except Exception as e:
                        print(f"garmin_push: cleanup {w['workoutId']}: {e}", file=sys.stderr)
    finally:
        for fd in fds:
            os.close(fd)
    json.dump(out, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
