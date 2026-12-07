#!/usr/bin/env python3
"""health-planner: day plans, a daily health summary note and the weekly calorie rule, over an Obsidian vault.

Reads the daily-note frontmatter that garmin-intervals-obsidian (or anything else) writes: calories,
protein, carbs, fat, weight, sleep, HRV, readiness, kcal_burned, water, blood pressure and the `actual`
entries for watch workouts; the targets in <HEALTH_DIR>/Goals.md and the program in
<HEALTH_DIR>/Training/Program.md (examples/ has both).

    health.py daily [--date D ...]     # <HEALTH_DIR>/_Daily/<D>.md for yesterday, today and tomorrow (or the dates)
    health.py context [--days 28]      # the last weeks as JSON: targets, weigh-ins, the days' numbers
    health.py plan-day [D|tomorrow] [--reset]   # draft <HEALTH_DIR>/Plans/<D>.md and apply it
    health.py plan-week [this|next]    # plan-day for each day of the week (this: from tomorrow)
    health.py apply D                  # validate a plan file, sync it with the calendar, push the session
    health.py plan-context D           # one day as JSON: plan, menu, free time, last sets
    health.py menu D                   # the day's menu after the diet filter
    health.py water-check [--dry-run]  # ping the phone (KDE Connect) when behind on water
    health.py groceries [next|this] [--until D]   # shopping list for the packed snacks → <HEALTH_DIR>/Groceries + the calendar
    health.py bedtime [--at ISO]       # lights out: tomorrow's wake from bedtime + schedule → both plans + the calendar
    health.py evening                  # the next 7 days; on the planning day (Goals groceries.plan_on) next week and its list too

`apply` (planner.py) syncs a plan's blocks with a Google Calendar (gcal.py) and pushes a changed session
to Intervals.icu (a calendar event) and Garmin Connect (a workout scheduled for the watch) (push.py).

`daily` also applies the weekly rule once a week, on Monday: when the 14-day weight trend is under the
low end of Goals `rate_kg_month`, kcal +150; over the high end, kcal −100 (needs ≥4 weigh-ins over
≥10 days and two weeks since `start_date`). Logged in Goals.md's changelog.

Writes only files it generated (`generator: health`), and only when their bytes change. With HOST_CHECK
set, the commands that write do nothing unless `$HOST_CHECK is-active` succeeds (garmin-intervals-obsidian's
host.sh is one). Settings: config.py and .env.example. Deps: PyYAML; python-dateutil for repeating calendar
events; cryptography for the Google Calendar sync.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import HEALTH_DIR, bp_keys, daily_note_path, daily_notes, read_frontmatter, rel, require_vault, upsert_frontmatter  # noqa: E402
from config import path_setting, setting  # noqa: E402

HEALTH = HEALTH_DIR
GOALS = HEALTH / "Goals.md"
OUT_DAILY = HEALTH / "_Daily"
POLL_DIR = path_setting("GARMIN_POLL_DIR", "~/.local/share/garmin-connect-poll")
HOST = setting("HOST_CHECK")  # an executable; `$HOST_CHECK is-active` exits 0 on the machine that should run
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
STATE = path_setting("HEALTH_STATE", "~/.local/state/health-planner")
RAW = path_setting("BRIDGE_DATA_DIR", "~/.local/share/garmin-intervals-bridge") / "raw"
BP = ("bp_sys_am", "bp_dia_am", "bp_pulse_am", "bp_sys_pm", "bp_dia_pm", "bp_pulse_pm")
KEYS = ("sleep", "sleep_score", "hrv", "hrv_7d", "rhr", "readiness", "body_battery_max", "stress_avg", "steps",
        "intensity_min", "kcal_burned", "calories", "protein", "carbs", "fat", "water_l", "weight", "body_fat",
        "muscle_mass", "vo2max") + BP
GYM_MIN = 20  # minutes of #act/exercise in a day that count as a session


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def num(v):
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def fmt(v, nd=0):
    return "–" if v is None else (f"{v:.{nd}f}" if nd else f"{round(v):d}")


def safe(s, limit=40) -> str:
    """Garmin names into one inert line (no wikilinks, embeds, code, tables or Templater)."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()[:limit]
    return re.sub(r"[`<>\[\]#|$%\\*_={}^~]", "", s)


# ------------------------------------------------------------------- inputs
def goals() -> dict:
    g, _ = read_frontmatter(GOALS) if GOALS.exists() else ({}, "")
    kcal, p, f = num(g.get("kcal")) or 2000, num(g.get("protein")) or 100, num(g.get("fat")) or 65
    c = num(g.get("carbs"))
    g["targets"] = {"kcal": kcal, "protein": p, "fat": f, "carbs": c if c is not None else max(0.0, (kcal - 4 * p - 9 * f) / 4)}
    return g


def mins(e) -> float:
    try:
        s, t = (dt.datetime.strptime(str(e[k]), "%H:%M") for k in ("start", "end"))
    except (KeyError, ValueError):
        return 0.0
    return max(0.0, (t - s).total_seconds() / 60)


def avg_hr(gid) -> int | None:
    for p in POLL_DIR.glob(f"activities/*_{gid}.json"):
        try:
            return json.loads(p.read_text()).get("averageHR")
        except (OSError, ValueError):
            return None
    return None


def days(start: dt.date, end: dt.date) -> dict[dt.date, dict]:
    """date -> the KEYS present in the day's frontmatter, plus `workouts` (the ledger's exercise entries)."""
    out = {}
    for d, p in daily_notes(start, end):
        fm, _ = read_frontmatter(p)
        row = {k: fm[k] for k in KEYS if fm.get(k) not in (None, "")}
        row["workouts"] = [{"name": safe(e.get("name") or e.get("note")), "tag": e.get("tag"), "start": e.get("start"),
                            "min": round(mins(e)), "avg_hr": avg_hr(e["garmin_id"]) if e.get("garmin_id") else None}
                           for e in (fm.get("actual") or []) if isinstance(e, dict) and str(e.get("tag", "")).startswith("exercise")]
        out[d] = row
    return out


def weigh_ins(g: dict) -> list[tuple[dt.date, float]]:
    """Every weigh-in: Goals.md's pre-bridge list, then each daily note's `weight` (all of them, not a window)."""
    w = {}
    for e in g.get("weigh_ins_before_sync") or []:
        try:
            w[dt.date.fromisoformat(str(e["date"]))] = float(e["kg"])
        except (KeyError, TypeError, ValueError):
            pass
    for d, p in daily_notes():
        kg = num(read_frontmatter(p)[0].get("weight"))
        if kg is not None:
            w[d] = kg
    return sorted(w.items())


def slope_kg_month(series, end: dt.date, span: int, min_n: int, min_days: int) -> float | None:
    pts = [(d, kg) for d, kg in series if end - dt.timedelta(days=span) < d <= end]
    if len(pts) < min_n or (pts[-1][0] - pts[0][0]).days < min_days:
        return None
    xs = [(d - pts[0][0]).days for d, _ in pts]
    ys = [kg for _, kg in pts]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return None if not den else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 30.44


def weight_stats(series, day: dt.date) -> dict:
    upto = [(d, kg) for d, kg in series if d <= day]
    week = [kg for d, kg in upto if (day - d).days < 7]
    return {"latest": upto[-1][1] if upto else None, "latest_date": upto[-1][0].isoformat() if upto else None,
            "avg_7d": round(sum(week) / len(week), 2) if week else None,
            "trend_kg_month_28d": slope_kg_month(series, day, 28, 3, 7)}


def gym_days(rows: dict, start: dt.date, end: dt.date) -> int:
    return sum(1 for d, r in rows.items() if start <= d <= end and sum(w["min"] for w in r["workouts"]) >= GYM_MIN)


# ------------------------------------------------------------- weekly rule
def monday_rule(today: dt.date, g: dict, series) -> str | None:
    log_ = [str(x) for x in g.get("changelog") or []]
    if today.weekday() != 0 or any(x.startswith(today.isoformat()) for x in log_):
        return None
    try:
        start = dt.date.fromisoformat(str(g.get("start_date")))
    except ValueError:
        return None
    lo, hi = (g.get("rate_kg_month") or [0.25, 0.5])[:2]
    s = slope_kg_month(series, today, 14, 4, 10)
    if (today - start).days < 14 or s is None or lo <= s <= hi:
        return None
    step = 150 if s < lo else -100
    kcal = int(num(g.get("kcal")) or 2000) + step
    line = f"{today}: weight trend {s:+.2f} kg/month (target {lo}–{hi}) → kcal {kcal} ({step:+d})"
    upsert_frontmatter(GOALS, {"kcal": kcal, "changelog": log_ + [line]})
    log(line)
    return line


# ------------------------------------------------------------------ outputs
def write_if_changed(path: Path, text: str) -> bool:
    if path.exists():
        old = path.read_text(encoding="utf-8")
        if old == text:
            return False
        if old.strip() and "\ngenerator: health\n" not in old[:200]:
            log(f"{rel(path)}: not generated by health.py; left alone")
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return True


def render_daily(day: dt.date, g: dict, rows: dict, series) -> str:
    import planner
    t, r = g["targets"], rows.get(day, {"workouts": []})
    macro = lambda k, unit="": f"{fmt(num(r.get(k)))} / {fmt(t['kcal' if k == 'calories' else k])}{unit}"  # noqa: E731
    ws = weight_stats(series, day)
    trend = ws["trend_kg_month_28d"]
    lo, hi = (g.get("rate_kg_month") or [0.25, 0.5])[:2]
    wline = (f"**Weight** {fmt(ws['latest'], 1)} kg" + (f" ({ws['latest_date'][5:]})" if ws["latest_date"] else "")
             + f" · 7-day avg {fmt(ws['avg_7d'], 1)} · 28-day trend "
             + (f"{trend:+.2f} kg/mo" if trend is not None else "– (weigh in daily)") + f" · target {float(lo):+g} to {float(hi):+g} kg/mo")
    monday = day - dt.timedelta(days=day.weekday())
    yday = rows.get(day - dt.timedelta(days=1), {"workouts": []})["workouts"]
    ylast = "rest" if not yday else ", ".join(f"{w['name']} {w['min']} min" + (f" ({w['avg_hr']} bpm)" if w["avg_hr"] else "") for w in yday)
    today_w = ", ".join(f"{w['name']} {w['min']} min" for w in r["workouts"]) or "not yet"
    rec = (f"**Recovery** sleep {fmt(num(r.get('sleep')), 1)} h · readiness {fmt(num(r.get('readiness')))} · "
           f"HRV {fmt(num(r.get('hrv')))} (7d {fmt(num(r.get('hrv_7d')))}) · RHR {fmt(num(r.get('rhr')))}")
    bp = lambda part: (f"{fmt(num(r.get(f'bp_sys_{part}')))}/{fmt(num(r.get(f'bp_dia_{part}')))}"  # noqa: E731
                       if r.get(f"bp_sys_{part}") is not None else "–")
    goal_l = water_goal(day, g)
    vitals = (f"**💧** {fmt(num(r.get('water_l')), 1)} / {goal_l:.1f} L · **🩺 BP** {bp('am')} am · {bp('pm')} pm"
              + (f" · muscle {fmt(num(r.get('muscle_mass')), 1)} kg" if r.get("muscle_mass") is not None else ""))
    return "\n".join([
        "---", "generator: health", f"date: {day}", "---",
        f"**Food** {macro('calories')} kcal · P {macro('protein', ' g')} · C {macro('carbs', ' g')} · F {macro('fat', ' g')} · burned {fmt(num(r.get('kcal_burned')))}",
        "", wline, "",
        f"**Gym** {gym_days(rows, monday, day)} / {len(g.get('gym', {}).get('days') or [])} this week · today: {today_w} · yesterday: {ylast}",
        "", rec, "", vitals, "", *plan_block(day), *([""] + grocery_block(day) if grocery_block(day) else []), "",
        *(["```dataviewjs", *planner.dv_view("health-plan", day), "```", ""] if planner.DV_DIR else []),
    ])


def water_goal(day: dt.date, g: dict) -> float:
    """Garmin's goal for the day (it adds sweat loss on workout days), else Goals.md's."""
    try:
        ml = (json.loads((RAW / f"{day}.json").read_text()).get("data") or {}).get("hydration", {}).get("goalInML")
    except (OSError, ValueError, AttributeError):
        ml = None
    return max(float((g.get("water") or {}).get("goal_l") or 2.8), (ml or 0) / 1000)


def grocery_block(day: dt.date) -> list[str]:
    """On a shopping day, the list itself (Day Planner shows a calendar event's title, never its description)."""
    out = []
    for p in sorted((HEALTH / "Groceries").glob("*.md")):
        fm, body = read_frontmatter(p)
        if fm.get("type") != "health-groceries":
            continue
        items = " · ".join(safe(x, 60) for x in re.findall(r"^- \*\*(.+?)\*\*", body, re.M))
        if str(fm.get("shop", ""))[:10] == day.isoformat():
            out.append(f"**🛒 Groceries today** ([[{rel(p.with_suffix(''))}|list]]): " + items)
    return out


def plan_block(day: dt.date) -> list[str]:
    """The day's plan in a few lines: the session, then each meal with its picks."""
    import planner
    plan = planner.read_plan(day)
    if plan.get("type") != "health-plan":
        return []
    w, tot, dropped = plan.get("workout") or {}, planner.totals(plan), set(plan.get("dropped") or [])
    gym = (f"{'🚶' if w.get('rest') else '🏋'} {w.get('start') or '–'} {safe(w.get('name'))}" + (" (light)" if w.get("light") else "")) if w else "no session"
    out = [f"**Plan** {gym} · 🍽 ≈ {tot['kcal']} kcal · P {tot['p']} g · [[{rel(planner.plan_path(day).with_suffix(''))}|plan]]"]
    out += [f"- ⚠ {safe(x, 120)}" for x in (plan.get("checks") or [])[:2]]
    for m in plan.get("meals") or []:
        if m.get("id") in dropped:
            continue
        picks = ", ".join((planner.short(p.get("name")) if p.get("rec") else str(p.get("name"))) + (f" ×{p['servings']:g}" if float(p.get("servings") or 1) != 1 else "")
                          for p in sorted(m.get("picks") or [], key=lambda p: -(p.get("kcal") or 0))[:3])
        k, p = sum(x.get("kcal") or 0 for x in m.get("picks") or []), sum(x.get("p") or 0 for x in m.get("picks") or [])
        out.append(f"- {m.get('start')} {str(m.get('slot', '')).capitalize()}: {safe(picks, 90)} · {k} kcal · {p} g P")
    return out


def cmd_daily(dates: list[dt.date]) -> None:
    g = goals()
    rows = days(min(dates) - dt.timedelta(days=35), max(dates))
    series = weigh_ins(g)
    today = dt.date.today()
    if today in dates and monday_rule(today, g, series):
        g = goals()
    for d in dates:
        if write_if_changed(OUT_DAILY / f"{d}.md", render_daily(d, g, rows, series)):
            log(f"{d}: wrote {rel(OUT_DAILY / f'{d}.md')}")


def context(n: int, day: dt.date) -> str:
    g = goals()
    rows = days(day - dt.timedelta(days=max(n, 35)), day)
    series = weigh_ins(g)
    start = day - dt.timedelta(days=n - 1)
    return json.dumps({
        "today": day.isoformat(), "weekday": day.strftime("%A"),
        "goals": {k: g.get(k) for k in ("goal", "start_date", "start_weight", "height_cm", "rate_kg_month", "gym", "changelog")},
        "targets": {k: round(v) for k, v in g["targets"].items()},
        "weight": {**weight_stats(series, day), "weigh_ins": [[d.isoformat(), kg] for d, kg in series]},
        "gym_sessions_this_week": gym_days(rows, day - dt.timedelta(days=day.weekday()), day),
        "days": {d.isoformat(): r for d, r in sorted(rows.items()) if d >= start},
    }, indent=1, default=str)


# ------------------------------------------------------------------ plans
def plan_lock(wait: float = 300):
    """One planner at a time: the timers, the 30-minute daily run and a command run by hand can overlap."""
    STATE.mkdir(parents=True, exist_ok=True)
    fd = os.open(STATE / "plan.lock", os.O_RDWR | os.O_CREAT, 0o600)
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= end:
                os.close(fd)
                return None
            time.sleep(1)


def parse_day(s: str) -> dt.date:
    """ISO date, today, tomorrow, or scheduled (tomorrow from 20:00 on, else today)."""
    t, now = dt.date.today(), dt.datetime.now()
    return {"today": t, "tomorrow": t + dt.timedelta(days=1),
            "scheduled": t + dt.timedelta(days=1) if now.hour >= 20 else t}.get(s) or dt.date.fromisoformat(s)


def apply_day(day: dt.date, g: dict, push_: bool = True, prog: dict | None = None, cleanup: bool = False) -> list[str]:
    """Validate the day's plan file, sync it with the plan calendar (where the blocks live: a move on the
    phone moves the block, a delete skips it), push a changed session (planner.py, gcal.py, push.py)."""
    import planner
    import push
    plan = planner.read_plan(day)
    if plan.get("type") != "health-plan":
        return []
    out = []
    plan["checks"] = planner.validate(day, plan, g)
    pushed, today = dict(plan.get("pushed") or {}), dt.date.today()
    pushed.pop("gcal", None)
    cal = calendar_id(g)
    if push_ and cal and today <= day <= today + dt.timedelta(days=8):
        import gcal
        try:
            res = gcal.sync_day(cal, day, planner.phone_blocks(plan), pushed.get("gcal_seen"), tuple(plan.get("dropped") or []))
            for i, (s, e) in res["moved"].items():
                planner.set_time(plan, i, s, e)
                out.append(f"{i} moved to {s} (calendar)")
            if res["deleted"]:
                plan["dropped"] = sorted(set(plan.get("dropped") or []) | set(res["deleted"]))
                out.append("skipped (deleted in the calendar): " + ", ".join(res["deleted"]))
            pushed["gcal_seen"] = res["seen"]
            if res["changed"]:
                out.append("calendar " + " ".join(res["changed"]))
        except Exception as e:
            plan["checks"].append(f"phone calendar sync failed: {e}")
    h = planner.workout_hash(plan)
    targets = (g.get("gym") or {}).get("push", ["intervals", "garmin"]) or []
    if push_ and targets and 0 <= (day - dt.date.today()).days <= 7 and pushed.get("hash") != h:
        prog = planner.program() if prog is None else prog
        w, ok = plan.get("workout") or {}, True
        if "intervals" in targets:
            try:
                pushed["intervals"] = push.push_intervals(day, w)
                out.append("intervals event " + ("upserted" if pushed["intervals"] else "removed"))
            except Exception as e:
                ok = False
                plan["checks"].append(f"intervals push failed: {e}")
        if "garmin" in targets:
            try:
                if w.get("start") and not w.get("rest"):
                    item = {"date": str(day), "name": f"H · {w.get('name')} · {day:%m-%d}", "garmin_id": pushed.get("garmin_id"),
                            "workout": {**w, "rest_s": prog.get("rest_s")},
                            "garmin": {k: v.get("garmin") for k, v in (prog.get("exercises") or {}).items()}}
                    res = push.push_garmin([item], cleanup_before=str(dt.date.today()) if cleanup else None)
                    r = (res.get("results") or {}).get(str(day)) or {}
                    if r.get("error"):
                        raise RuntimeError(r["error"])
                    pushed["garmin_id"] = r["garmin_id"]
                    out.append(f"garmin workout {r['garmin_id']} scheduled")
                elif pushed.get("garmin_id"):
                    push.push_garmin([], delete=[pushed.pop("garmin_id")])
                    out.append("garmin workout removed")
            except Exception as e:
                ok = False
                plan["checks"].append(f"garmin push failed: {e}")
        if ok:
            pushed["hash"] = h
    plan["pushed"] = pushed
    if planner.write_plan(day, plan):
        out.append("plan file updated")
    return out


def cmd_plan(dates: list[dt.date], reset: bool = False, push_: bool = True, apply_only: bool = False) -> int:
    import planner
    fd = plan_lock()
    if fd is None:
        log("another planner run holds the lock; nothing done")
        return 1
    try:
        g, prog = goals(), planner.program()
        cfm = planner.courses()
        sets = None if apply_only else planner.last_sets(min(dates))
        for i, d in enumerate(dates):
            if not apply_only:
                planner.write_plan(d, planner.plan_day(d, g, reset=reset, prog=prog, cfm=cfm, sets=sets))
            changed = apply_day(d, g, push_, prog, cleanup=i == 0 and not apply_only)
            log(f"{d}: " + ("; ".join(changed) if changed else "no change"))
    finally:
        os.close(fd)
    t = dt.date.today()
    cmd_daily(sorted({d for d in dates if t - dt.timedelta(days=1) <= d <= t + dt.timedelta(days=1)}) or [t])
    return 0


def week_of(which: str) -> list[dt.date]:
    t = dt.date.today()
    mon = t - dt.timedelta(days=t.weekday()) + dt.timedelta(days=7 if which == "next" else 0)
    return [d for d in (mon + dt.timedelta(days=i) for i in range(7)) if d > t]


def calendar_id(g: dict) -> str | None:
    """The Google Calendar the blocks go to: GCAL_CALENDAR_ID, else Goals.md phone.calendar_id (None: no sync)."""
    return setting("GCAL_CALENDAR_ID") or (g.get("phone") or {}).get("calendar_id")


def plan_context(day: dt.date) -> str:
    """One day as JSON, for steering it by hand or from another tool: the plan, the day's menu (after the diet
    filter; numbers per serving), busy and free time, hall hours, snack options, the program's sessions and
    the last logged sets."""
    import diet
    import planner
    g = goals()
    plan = {k: v for k, v in planner.read_plan(day).items() if k not in ("rendered", "pushed", "applied")}
    menu = diet.compact(planner.menus.menu(day)) if not planner.on_break(day, planner.courses()) else {}
    b = planner.busy(day)
    free = [f"{planner.tstr(s)}-{planner.tstr(e)}" for s, e in planner.gaps(5 * 60, 22 * 60, [(x["s"], x["e"]) for x in b]) if e - s >= 15]
    prog = planner.program()
    return json.dumps({
        "now": dt.datetime.now().isoformat(timespec="minutes"), "date": day.isoformat(), "weekday": day.strftime("%A"),
        "plan_file": rel(planner.plan_path(day)),
        "targets_goals": {k: round(v) for k, v in g["targets"].items()}, "plan": plan,
        "menu": menu_table(menu),
        "busy": [{"time": x["time"], "what": x["what"], "kind": x["kind"]} for x in b],
        "free_after_walking_buffers": free, "hall": (g.get("dining") or {}).get("hours"), "periods": (g.get("dining") or {}).get("periods"),
        "snacks": (g.get("dining") or {}).get("snacks"),
        "program": {"sessions": {k: v.get("name") for k, v in (prog.get("sessions") or {}).items()},
                    "exercises": {k: v.get("name") for k, v in (prog.get("exercises") or {}).items()}},
        "last_sets": planner.last_sets(day, fetch=False),
    }, separators=(",", ":"), default=str, ensure_ascii=False)


def menu_table(menu: dict) -> dict:
    """The day's menu once per item (Lunch and Dinner share most of theirs), as rows."""
    rows: dict[str, list] = {}
    for meal, v in menu.items():
        for it in v["items"]:
            r = rows.setdefault(it["rec"], [it["rec"], it["station"], it["name"], it["role"], it.get("serving"),
                                            it.get("kcal"), it.get("p"), it.get("c"), it.get("f"), ""])
            r[9] = (r[9] + " " + meal).strip()
    return {"fields": ["rec", "station", "name", "role", "serving", "kcal", "p", "c", "f", "meals"], "items": list(rows.values()),
            "excluded": {meal: len(v["excluded"]) for meal, v in menu.items()}}


# ------------------------------------------------------------------ BP and water, live
def garmin(tool: str, args: dict):
    import planner
    return planner.mcp(tool, args)


def bp_live(day: dt.date, g: dict, now: dt.datetime | None = None) -> None:
    """Today's readings from Garmin, 15 min after each planned check (Goals day.bp_am / bp_pm; the bridge's
    archive only has them the next day), at most every 25 min per slot, for 4 h."""
    p = daily_note_path(day)
    if not p.exists():
        return
    now, fm = now or dt.datetime.now(), read_frontmatter(p)[0]
    st = STATE / "bp.json"
    try:
        tried = json.loads(st.read_text())
    except (OSError, ValueError):
        tried = {}
    need = []
    import planner
    for part, key in (("am", "bp_am"), ("pm", "bp_pm")):
        when = (g.get("day") or {}).get(key)
        if not when:
            continue  # no check planned in that slot
        at = dt.datetime.combine(day, dt.time(*divmod(planner.tmin(when), 60)))
        last = tried.get(f"{day}|{part}")
        if (fm.get(f"bp_sys_{part}") is None and at + dt.timedelta(minutes=15) <= now <= at + dt.timedelta(hours=4)
                and (not last or now - dt.datetime.fromisoformat(last) >= dt.timedelta(minutes=25))):
            need.append(part)
            tried[f"{day}|{part}"] = now.isoformat(timespec="seconds")
    if not need:
        return
    STATE.mkdir(parents=True, exist_ok=True)
    st.write_text(json.dumps({k: v for k, v in tried.items() if k >= str(day - dt.timedelta(days=3))}))
    try:
        vals = bp_keys(garmin("get_blood_pressure", {"startDate": str(day), "endDate": str(day)})).get(day.isoformat()) or {}
    except Exception as e:
        log(f"{day}: blood pressure: {e}")
        return
    if vals and upsert_frontmatter(p, vals):
        log(f"{day}: BP " + ", ".join(f"{k}={v}" for k, v in vals.items()))


def food_log(day: dt.date, g: dict, now: dt.datetime | None = None, totals: bool = False) -> list[str]:
    """Planned meals → Garmin's food log once they're over (15 min after the end), as a Quick Add with the
    plan's kcal and macros, so you don't log them by hand; a block deleted from the calendar (dropped)
    isn't logged, and anything you log yourself just adds to the day (Goals.md phone.log_food).
    With `totals`, also the day's food and water so far → the daily note's calories/protein/carbs/fat and
    water_l (the bridge gives Intervals the day only after midnight; Intervals' numbers replace these then)."""
    import planner
    import push
    now, plan = now or dt.datetime.now(), planner.read_plan(day)
    done, dropped, todo = dict(plan.get("food_logged") or {}), set(plan.get("dropped") or []), []
    for m in plan.get("meals") or [] if (g.get("phone") or {}).get("log_food") else []:
        try:
            end = dt.datetime.combine(day, dt.time.fromisoformat(planner.tstr(planner.tmin(m["end"]))))
        except (KeyError, ValueError):
            continue
        if m.get("id") in done or m.get("id") in dropped or not m.get("picks") or end + dt.timedelta(minutes=15) > now:
            continue
        t = {k: sum(float(p.get(k) or 0) for p in m["picks"]) for k in ("kcal", "c", "p", "f")}
        todo.append({"key": m["id"], "date": str(day), "slot": m.get("slot"), "time": planner.tstr(planner.tmin(m["start"])),
                     "name": f"{str(m.get('slot', 'meal')).capitalize()}{planner.where_label(m.get('where'))} · plan", **t})
    if not todo and not totals:
        return []
    try:
        reply = push.push_garmin([], food=todo, nutrition=[str(day)] if totals else [])
    except Exception as e:
        return [f"food log failed: {e}"]
    out, res = [], reply.get("food") or {}
    for f in todo:
        r = res.get(f["key"], "no reply")
        if not r.startswith("error"):
            done[f["key"]] = r
        out.append(f"{f['key']}: {r}")
    if todo and plan:
        planner.write_plan(day, {**planner.read_plan(day), "food_logged": done})
    n = (reply.get("nutrition") or {}).get(str(day)) or {}
    p = daily_note_path(day)
    if totals and (n.get("calories") or n.get("water_ml")) and p.exists():
        upd = {k: round(float(n[k])) for k in ("calories", "protein", "carbs", "fat") if n.get(k) is not None and n.get("calories")}
        if n.get("water_ml"):  # logged water so far (the bridge hands Intervals a finished day only)
            upd["water_l"] = round(float(n["water_ml"]) / 1000, 2)
        if upsert_frontmatter(p, upd):
            out.append("totals " + ", ".join(f"{k} {v}" for k, v in upd.items()))
    return out


def water_expected(t: int, lo: int, hi: int, by18: float) -> float:
    """Share of the day's water that should be in by minute `t`: linear to `by18` at 18:00, then to 1 at `hi`."""
    if t <= lo:
        return 0.0
    if t <= 18 * 60:
        return by18 * (t - lo) / max(1, 18 * 60 - lo)
    return min(1.0, by18 + (1 - by18) * (t - 18 * 60) / max(1, hi - 18 * 60))


def phone() -> str | None:
    try:
        r = subprocess.run(["kdeconnect-cli", "-a", "--id-only"], capture_output=True, text=True, timeout=20)
        return (r.stdout.split() or [None])[0]
    except (OSError, subprocess.TimeoutExpired):
        return None


def ping(msg: str) -> bool:
    """One KDE Connect ping to the phone."""
    dev = phone()
    if not dev:
        log("ping: no reachable KDE Connect device")
        return False
    r = subprocess.run(["kdeconnect-cli", "-d", dev, "--ping-msg", msg], capture_output=True, text=True, timeout=30)
    if r.returncode:
        log(f"ping: kdeconnect-cli: {(r.stderr or r.stdout).strip()}")
    return r.returncode == 0


def water_check(dry: bool = False, now: dt.datetime | None = None) -> int:
    """Ping the phone when behind a front-loaded schedule (Goals.md water.remind); not in a class, an event
    or the gym block, at most once per `every_min`."""
    import planner
    g, now = goals(), now or dt.datetime.now()
    w = g.get("water") or {}
    rem, day, t = w.get("remind") or {}, now.date(), now.hour * 60 + now.minute
    lo, hi = planner.tmin(rem.get("from") or "07:00"), planner.tmin(rem.get("until") or "20:30")
    if not lo <= t <= hi:
        log("water: outside reminder hours")
        return 0
    plan = planner.read_plan(day)
    blocks = [(x["s"], x["e"], x["what"]) for x in planner.busy(day, lines=[]) if x["kind"] in ("class", "event")]
    wk = plan.get("workout") or {}
    if wk.get("start") and wk.get("end"):
        blocks.append((planner.tmin(wk["start"]), planner.tmin(wk["end"]), "gym"))
    now_in = [what for s, e, what in blocks if s + 10 <= t < e - 10]  # the walking buffers don't count
    raw = RAW / f"{day}.json"
    try:
        hyd = (json.loads(raw.read_text()).get("data") or {}).get("hydration") or {}
        fresh = time.time() - raw.stat().st_mtime < 40 * 60
    except (OSError, ValueError):
        hyd, fresh = {}, False
    if not fresh:
        try:
            hyd = garmin("get_hydration", {"date": str(day)}) or hyd
        except Exception as e:
            log(f"water: live hydration: {e}")
    have = float(hyd.get("valueInML") or 0)
    goal = max(float(w.get("goal_l") or 2.8) * 1000, float(hyd.get("goalInML") or 0))
    want = goal * water_expected(t, lo, hi, float(rem.get("by_18") or 0.85))
    st = STATE / "water.json"
    try:
        last = dt.datetime.fromisoformat(json.loads(st.read_text()).get("last"))
    except (OSError, ValueError, TypeError):
        last = None
    behind = want - have
    msg = f"💧 ~{int(min(500, max(250, round(behind / 250) * 250)))} ml now ({have / 1000:.1f}/{goal / 1000:.1f} L)"
    why = ("in " + now_in[0] if now_in else "on track" if behind < 250 else
           # 5 min slack: the half-hourly timer fires a few seconds either side, which skipped a due ping by 8 s
           "pinged recently" if last and now - last < dt.timedelta(minutes=int(rem.get("every_min") or 90) - 5) else None)
    log(f"water: {have:.0f}/{goal:.0f} ml, expected {want:.0f}: " + (why or f"ping: {msg}"))
    if why or dry:
        return 0
    if setting("WATER_CUE_CMD"):  # anything else to do with a reminder (a light, a sound): run with the message
        h = subprocess.run([*setting("WATER_CUE_CMD").split(), msg], capture_output=True, text=True, timeout=120)
        if h.returncode:
            log(f"water: WATER_CUE_CMD failed: {(h.stderr or h.stdout).strip().splitlines()[-1:]}")
    dev = phone()
    if not dev:
        log("water: no reachable KDE Connect device")
        return 0
    r = subprocess.run(["kdeconnect-cli", "-d", dev, "--ping-msg", msg], capture_output=True, text=True, timeout=30)
    if r.returncode == 0:
        STATE.mkdir(parents=True, exist_ok=True)
        st.write_text(json.dumps({"last": now.isoformat(timespec="seconds")}))
    else:
        log(f"water: kdeconnect-cli: {(r.stderr or r.stdout).strip()}")
    return 0


# ------------------------------------------------------------------ groceries
def cmd_groceries(days: list[dt.date], shop: dt.date, again: bool = False) -> int:
    """The shopping list for the packed snacks of `days` → <HEALTH_DIR>/Groceries/<week>.md and an all-day "🛒"
    event on the shopping day in the plan calendar; the days' snacks are then kept as planned
    (plan["groceries"]) unless steered or reset."""
    import planner
    g = goals()
    key = f"{days[0]:%G-W%V}" + ("" if days[0].weekday() == 0 and len(days) == 7 else f"-{days[0]:%m%d}")
    bought = {planner.read_plan(d).get("groceries") for d in days} - {None, key}
    if not again and all(planner.read_plan(d).get("groceries") not in (None, key) for d in days):
        log(f"groceries: {days[0]}–{days[-1]} already bought for ({', '.join(sorted(bought))}); nothing to write (--again to redo)")
        return 0
    stock = last_stock(shop, key)
    swapped = planner.consolidate(days, g, stock)
    for _d, c in swapped:
        log(f"groceries: swapped {c} (its item had one use only)")
    lst = planner.groceries(days, g, stock)
    text, note = planner.grocery_text(days, lst), planner.grocery_text(days, lst, md=True)
    span = f"{days[0]:%a %-d %b} – {days[-1]:%a %-d %b}"
    left = {r["item"]: r["left"] for r in lst["items"] if r["keeps"] and r["left"] > 0}
    left |= {k: v for k, v in stock.items() if k not in {r["item"] for r in lst["items"]}}
    cold = [planner.plural(r["item"], 2).partition(" (")[0] for r in lst["items"] if r["cold"]]
    body = "\n".join([f"# 🛒 Groceries for {span}", "", f"Shop **{shop:%a %-d %b}**."
                       + (f" Keep the {' and '.join(cold)} cold." if cold else ""), "", note, ""])
    out = HEALTH / "Groceries" / f"{key}.md"
    items = [item_row(r) for r in lst["items"] if r["buy"] > 0]
    if write_if_changed(out, "\n".join(["---", "generator: health", "type: health-groceries", f"week: {key}", f"shop: {shop}",
                                         f"days: [{', '.join(str(d) for d in days)}]",
                                         "left: " + json.dumps({k: round(v, 2) for k, v in left.items()}),
                                         "items: " + json.dumps(items, ensure_ascii=False), "---", body])):
        log(f"wrote {rel(out)}")
    for d in days:  # bought for: the planner keeps these snacks
        plan = planner.read_plan(d)
        if plan.get("type") == "health-plan" and plan.get("groceries") != key:
            planner.write_plan(d, {**plan, "groceries": key})
    for d in sorted({d for d, _ in swapped}):  # the calendar blocks show the new snack
        apply_day(d, g)
    cal = calendar_id(g)
    if cal:
        import gcal
        try:
            log("calendar: groceries " + gcal.upsert_note(cal, f"groceries-{key}", shop, f"🛒 Groceries for {span}", text))
        except Exception as e:
            log(f"calendar: groceries failed: {e}")
    print(text)
    return 0


def item_row(r: dict) -> dict:
    """A planner.groceries row → its `items:` entry in the list's frontmatter (what to buy, in packs when the item has one)."""
    row = {"item": r["item"], "buy": round(r["packs"] if r.get("pack") else r["buy"], 2),
           "unit": (r.get("pack_name") or "pack") if r.get("pack") else (r.get("unit") or "")}
    if r.get("cold"):
        row["cold"] = True
    return row


def last_stock(shop: dt.date, key: str) -> dict:
    """What the last list before `shop` said is left at home (shelf-stable items only)."""
    prev = [(str(fm.get("shop"))[:10], fm) for fm, _ in (read_frontmatter(p) for p in (HEALTH / "Groceries").glob("*.md"))
            if fm.get("week") != key and str(fm.get("shop"))[:10] < shop.isoformat()]
    return dict(max(prev, key=lambda x: x[0])[1].get("left") or {}) if prev else {}


def grocery_days(which: str, until: dt.date | None = None) -> tuple[list[dt.date], dt.date]:
    """(days, shopping day): `next` = next Mon–Sun, bought on the Goals.md grocery day before it; `this` = the
    rest of this week from tomorrow (or through `until`), bought today."""
    t = dt.date.today()
    if until:
        return [t + dt.timedelta(days=i) for i in range(1, (until - t).days + 1)], t
    if which == "this":
        return [d for d in (t + dt.timedelta(days=i) for i in range(1, 8)) if d.isocalendar()[1] == t.isocalendar()[1]] or [t + dt.timedelta(days=1)], t
    mon = t - dt.timedelta(days=t.weekday()) + dt.timedelta(days=7)
    days = [mon + dt.timedelta(days=i) for i in range(7)]
    shop = days[0] - dt.timedelta(days=(days[0].weekday() - WD.index((goals().get("groceries") or {}).get("day") or "Sun")) % 7 or 7)
    return days, shop


def cmd_evening() -> int:
    """The evening run: keep the next 7 days planned (tomorrow first). On the planning day (Goals.md
    groceries.plan_on, default Wednesday, early enough for anything ordered to arrive) the rest of next week
    is drafted too (meals use the fallback until the menu is out; the nightly runs redraft them, the snacks
    stay) and its grocery list is written."""
    t = dt.date.today()
    cmd_plan([t + dt.timedelta(days=i) for i in range(1, 8)])
    if WD[t.weekday()] == ((goals().get("groceries") or {}).get("plan_on") or "Wed"):
        days, shop = grocery_days("next")
        rest = [d for d in days if d > t + dt.timedelta(days=7)]  # the list needs every day of next week planned
        if rest:
            cmd_plan(rest)
        rc = cmd_groceries(days, shop)
        ping("🛒 next week's grocery list is ready")
        return rc
    return 0


def cmd_bedtime(at: dt.datetime) -> int:
    """Lights out at `at` (run it when you go to bed, or from whatever turns the lights off): tomorrow's wake is
    recomputed from when you actually fall asleep and tomorrow's schedule (planner.wake_after), both plans are
    updated (bed_moved) and synced with the plan calendar. Prints the wake as HH:MM, for an alarm or a light."""
    import planner
    g = goals()
    night = at.date() - dt.timedelta(days=0 if at.hour >= 5 else 1)  # after midnight it is still last night
    day = night + dt.timedelta(days=1)
    asleep = at + dt.timedelta(minutes=int((g.get("sleep") or {}).get("latency_min") or 30))
    cfm = planner.courses()
    wake, why = planner.wake_after(asleep, day, g, cfm, planner.busy(day, cfm))
    fd = plan_lock()
    if fd is None:
        log("another planner run holds the lock; nothing done")
        return 1
    try:
        for d in (night, day):  # a block moved on the phone since the last run comes in first
            apply_day(d, g)
        p_night, p_day = planner.read_plan(night), planner.read_plan(day)
        if p_night.get("type") != "health-plan" or p_day.get("type") != "health-plan":
            log(f"no health plan for {night} or {day}; run `health plan-day {day}` first")
            return 1
        planner.bed_moved(p_night, p_day, at, wake, why, g)
        planner.write_plan(night, p_night)
        planner.write_plan(day, p_day)
        for d in (night, day):
            changed = apply_day(d, g)
            log(f"{d}: " + ("; ".join(changed) if changed else "no change"))
    finally:
        os.close(fd)
    cmd_daily(sorted({night, day}))
    log(f"lights out {at:%H:%M}: wake {wake:%a %H:%M} ({why})")
    print(f"{wake:%H:%M}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("daily")
    d.add_argument("--date", action="append", type=dt.date.fromisoformat)
    c = sub.add_parser("context")
    c.add_argument("--days", type=int, default=28)
    c.add_argument("--date", type=dt.date.fromisoformat, default=dt.date.today())
    pd = sub.add_parser("plan-day")
    pd.add_argument("day", nargs="*", default=["scheduled"])
    pd.add_argument("--reset", action="store_true", help="redraft from scratch (forget steering and deleted blocks)")
    pw = sub.add_parser("plan-week")
    pw.add_argument("which", nargs="?", default="next", choices=["this", "next"])
    ap_ = sub.add_parser("apply")
    ap_.add_argument("day", nargs="+")
    pc = sub.add_parser("plan-context")
    pc.add_argument("day")
    mn = sub.add_parser("menu")
    mn.add_argument("day")
    wc = sub.add_parser("water-check")
    wc.add_argument("--dry-run", action="store_true")
    ev = sub.add_parser("evening")
    bt = sub.add_parser("bedtime")
    bt.add_argument("--at", type=dt.datetime.fromisoformat, help="lights out (default now)")
    gr = sub.add_parser("groceries")
    gr.add_argument("which", nargs="?", default="next", choices=["this", "next"])
    gr.add_argument("--until", type=dt.date.fromisoformat, help="shop today for every day from tomorrow through this date")
    gr.add_argument("--again", action="store_true", help="write the list even if those days were already bought for")
    for p in (d, pd, pw, ap_, wc, ev, gr, bt):
        p.add_argument("--force", action="store_true", help="run even if this machine is not the elected host")
    for p in (pd, pw, ap_):
        p.add_argument("--no-push", action="store_true", help="don't push sessions to Intervals.icu / Garmin")
    a = ap.parse_args()
    if a.cmd == "menu":
        import diet
        import planner
        print(json.dumps(diet.compact(planner.menus.menu(parse_day(a.day))), indent=1, ensure_ascii=False))
        return 0
    require_vault()
    if a.cmd == "context":
        print(context(a.days, a.date))
        return 0
    if a.cmd == "plan-context":
        print(plan_context(parse_day(a.day)))
        return 0
    if not a.force and HOST and subprocess.run([*HOST.split(), "is-active"], stdout=subprocess.DEVNULL).returncode != 0:
        log(f"not the active host ({HOST} is-active); nothing done")
        return 0
    if a.cmd == "daily":
        t = dt.date.today()
        if not a.date:
            g = goals()
            bp_live(t, g)
            fd = plan_lock(wait=0)  # a planner run is busy: it applies and renders itself
            if fd is not None:
                try:
                    import planner
                    for day in (t + dt.timedelta(days=i) for i in range(8)):  # moves/deletes on the phone, any day ahead
                        if planner.read_plan(day):
                            changed = apply_day(day, g)
                            if changed:
                                log(f"{day}: " + "; ".join(changed))
                    for day in (t - dt.timedelta(days=1), t):
                        for x in food_log(day, g, totals=day == t):
                            log(f"{day}: food {x}")
                finally:
                    os.close(fd)
        cmd_daily(a.date or [t - dt.timedelta(days=1), t, t + dt.timedelta(days=1)])
        return 0
    if a.cmd == "plan-day":
        return cmd_plan([parse_day(x) for x in a.day], reset=a.reset, push_=not a.no_push)
    if a.cmd == "plan-week":
        return cmd_plan(week_of(a.which), push_=not a.no_push)
    if a.cmd == "apply":
        return cmd_plan([parse_day(x) for x in a.day], push_=not a.no_push, apply_only=True)
    if a.cmd == "water-check":
        return water_check(a.dry_run)
    if a.cmd == "evening":
        return cmd_evening()
    if a.cmd == "bedtime":
        return cmd_bedtime((a.at or dt.datetime.now()).replace(second=0, microsecond=0))
    if a.cmd == "groceries":
        return cmd_groceries(*grocery_days(a.which, a.until), again=a.again)
    return 2


if __name__ == "__main__":
    sys.exit(main())
