"""Planned sessions out: Intervals.icu calendar events (for plan compliance) and Garmin workouts (for the watch).

Intervals: one WORKOUT event per day, upserted by `external_id: health-<date>` through `POST
/events/bulk?upsert=true` (urllib, Basic auth with INTERVALS_API_KEY, an explicit User-Agent because
Cloudflare turns Python's default one away); a day that no longer has a session is deleted by external_id.
Garmin: garmin_push.py, run with GARMIN_PYTHON (the bridge's venv, which has garminconnect). If Intervals
also sends planned workouts to Garmin for you (its `icu_garmin_upload_workouts` setting), turn that off or
leave `garmin` out of Goals gym.push, so the watch gets each session once.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import ENV_FILE, path_setting, setting, zone_name  # noqa: E402

GIB = path_setting("GARMIN_PYTHON", "~/.venvs/gib/bin/python")
HERE = Path(__file__).resolve().parent
UA = "health-planner/1.0 (+intervals.icu API)"


def intervals(method: str, path: str, body=None):
    key, ath = setting("INTERVALS_API_KEY"), setting("INTERVALS_ATHLETE_ID", "0")
    if not key:
        raise RuntimeError(f"no INTERVALS_API_KEY (environment or {ENV_FILE})")
    req = urllib.request.Request(f"https://intervals.icu/api/v1/athlete/{ath}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Basic " + base64.b64encode(f"API_KEY:{key}".encode()).decode(),
                                          "User-Agent": UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return json.loads(data) if data.strip() else None


def describe(w: dict) -> str:
    rows = []
    if w.get("cardio"):
        c = w["cardio"]
        rows.append(f"{c.get('minutes')} min zone {c.get('zone', 2)} ({c.get('how', 'any machine')})")
    for e in w.get("exercises") or []:
        reps = f"{e['hold_s']} s" if e.get("hold_s") else e.get("reps", "8-12")
        rows.append(f"{e.get('superset', '')} {e.get('name')}: {e.get('sets')} x {reps}" + (f" @ {e['lb']:g} lb" if e.get("lb") else ""))
    if w.get("mobility"):
        rows.append(f"{w['mobility']} min mobility")
    return "\n".join(rows)


def intervals_event(day: dt.date, w: dict) -> dict:
    s, e = w["start"], w["end"]
    mins = (dt.datetime.strptime(e, "%H:%M") - dt.datetime.strptime(s, "%H:%M")).seconds // 60
    kind = "WeightTraining" if w.get("exercises") and not w.get("cardio") else "Workout"
    return {"category": "WORKOUT", "start_date_local": f"{day}T{s}:00", "type": kind, "name": w.get("name") or "Gym",
            "description": describe(w), "moving_time": mins * 60, "external_id": f"health-{day}"}


def push_intervals(day: dt.date, w: dict | None) -> str:
    """Upsert (or, with no session, delete) the day's event; returns the event id or ''."""
    if not w or w.get("rest") or not w.get("start"):
        intervals("PUT", "/events/bulk-delete", [{"external_id": f"health-{day}"}])
        return ""
    res = intervals("POST", "/events/bulk?upsert=true", [intervals_event(day, w)])
    return str((res or [{}])[0].get("id") or "")


def push_garmin(items: list[dict], delete: list = (), cleanup_before: str | None = None, timeout: int = 180, food: list = (),
                nutrition: list = ()) -> dict:
    req = {"upsert": items, "delete": list(delete), "cleanup_before": cleanup_before, "food": list(food), "nutrition": list(nutrition),
           "tz": zone_name()}
    r = subprocess.run([str(GIB), "-I", str(HERE / "garmin_push.py")], input=json.dumps(req), capture_output=True,
                       text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-400:])
    if r.stderr.strip():
        print(r.stderr.strip())
    return json.loads(r.stdout)
