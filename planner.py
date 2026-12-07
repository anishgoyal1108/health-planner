"""Day plans: the training session, meals from the day's menu, packed snacks, blood-pressure checks and
the sleep window → <HEALTH_DIR>/Plans/<D>.md.

A plan file's frontmatter is the plan (edit it to steer a day, and set `status: steered` so the nightly
redraft keeps your meals and session); its body is generated. `plan_day` drafts one from Goals.md (times, hall hours, snack options, targets),
Training/Program.md (rotation, sessions, progression), the busy time of the day (schedule.py: timetable,
calendar feeds, your own planner lines) and the day's menu (the menu provider). `validate` re-checks every
pick against the menu and the diet filter and recomputes macros. The blocks themselves live in a Google
Calendar (`phone_blocks` → gcal.py, two-way: a move there moves the block, a delete drops it); nothing is
written into the daily note.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diet  # noqa: E402
import schedule  # noqa: E402
from common import HEALTH_DIR, as_date, daily_note_path, read_frontmatter, rel  # noqa: E402
from config import path_setting, setting  # noqa: E402

menus = importlib.import_module(setting("MENU_PROVIDER", "dining"))  # anything with menu(day, offline=False)
HEALTH = HEALTH_DIR
GOALS, PLANS, PROGRAM = HEALTH / "Goals.md", HEALTH / "Plans", HEALTH / "Training" / "Program.md"
CACHE = path_setting("HEALTH_CACHE", "~/.cache/health-planner")
POLL_DIR = path_setting("GARMIN_POLL_DIR", "~/.local/share/garmin-connect-poll")
DV_DIR = setting("DV_DIR").strip("/")  # the vault folder holding dv/*.js; unset = no dataviewjs blocks
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
LB = 0.45359237
TIMED = re.compile(r"^\s*- \[(.)\] (\d\d):(\d\d) - (\d\d):(\d\d) (.*)$")
HALL = setting("DINING_NAME", "Dining hall")  # the `where` of a meal picked from the menu
MENU_FOR = {"breakfast": ("Breakfast", "Brunch"), "brunch": ("Brunch", "Breakfast"), "lunch": ("Lunch", "Brunch"),
            "dinner": ("Dinner",)}
CLASS_BUFFER, EVENT_BUFFER = 15, 10  # minutes kept free either side of a timetable meeting / a calendar event


def dv_view(name: str, day: dt.date) -> list[str]:
    """The dataviewjs lines that show one of the dv/ scripts for `day` ([] without DV_DIR)."""
    if not DV_DIR:
        return []
    opts = {"date": str(day), "plans": rel(PLANS)}
    if setting("DV_DAILY_FORMAT"):  # Luxon format of a daily note's path, when its file name is not the ISO date
        opts["daily"] = setting("DV_DAILY_FORMAT")
    return [f'await dv.view("{DV_DIR}/{name}", {json.dumps(opts, ensure_ascii=False)});']


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ------------------------------------------------------------------ time
def tmin(s) -> int:
    if isinstance(s, int) and not isinstance(s, bool):
        return s  # YAML 1.1 reads an unquoted 12:30 as the sexagesimal 750, which is the minutes
    h, m = str(s).strip().split(":")
    return int(h) * 60 + int(m)


def tstr(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def span(s) -> tuple[int, int]:
    a, b = re.split(r"\s*-\s*", str(s).strip())
    return tmin(a), tmin(b)


def overlaps(a0, a1, b0, b1) -> bool:
    return a0 < b1 and b0 < a1


def gaps(lo: int, hi: int, busy: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out, cur = [], lo
    for s, e in sorted(busy):
        if e <= cur or s >= hi:
            continue
        if s > cur:
            out.append((cur, s))
        cur = max(cur, e)
    if cur < hi:
        out.append((cur, hi))
    return out


def place(window: tuple[int, int], at: int, dur: int, busy: list[tuple[int, int]], min_dur: int = 20):
    """Best (start, end, short) for a `dur`-minute block in `window`, nearest `at`; a shorter one in the
    longest gap if nothing fits; None if not even `min_dur` fits."""
    gs = gaps(window[0], window[1], busy)
    fits = [(abs(min(max(at, s), e - dur) - at), min(max(at, s), e - dur)) for s, e in gs if e - s >= dur]
    if fits:
        s = min(fits)[1]
        return s, s + dur, False
    best = max(gs, key=lambda g: g[1] - g[0], default=None)
    if best and best[1] - best[0] >= min_dur:
        return best[0], best[1], True
    return None


# ------------------------------------------------------------------ inputs
def program() -> dict:
    return read_frontmatter(PROGRAM)[0] if PROGRAM.exists() else {}


def courses() -> dict:
    """The timetable note's frontmatter ({} without one: no classes, never on a break)."""
    return schedule.timetable()


def on_break(day: dt.date, cfm: dict) -> bool:
    """A break in the timetable, or outside its dates (the gym and the dining hall keep other hours then)."""
    sem = cfm.get("semester") or {}
    try:
        if day < as_date(sem.get("start")) or day > as_date(sem.get("end")):
            return True
    except (TypeError, ValueError):
        pass
    return any(as_date(b["from"]) <= day <= as_date(b["to"]) for b in sem.get("breaks") or [] if b.get("from"))


def _ics_fetch(url: str) -> str:
    """A calendar feed, cached 30 min (each plan or apply would refetch every calendar)."""
    p = CACHE / "ics" / (hashlib.sha1(url.encode()).hexdigest()[:16] + ".ics")
    if p.exists() and time.time() - p.stat().st_mtime < 1800:
        return p.read_text(encoding="utf-8")
    try:
        text = schedule.fetch_ics(url)
    except Exception:
        if p.exists():
            return p.read_text(encoding="utf-8")
        raise
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return text


def note_lines(day: dt.date) -> list[str]:
    p = daily_note_path(day)
    if not p.exists():
        return []
    text = p.read_text(encoding="utf-8")
    at = schedule.planner_section(text)
    return text[at[0]: at[1]].split("\n") if at else []


def busy(day: dt.date, cfm: dict | None = None, lines: list[str] | None = None, events: list[dict] | None = None) -> list[dict]:
    """[{s, e, what, kind}] in minutes: classes (± CLASS_BUFFER to get there), calendar events (± EVENT_BUFFER),
    your own planner lines."""
    out = []
    for m in schedule.meetings_for(day, cfm if cfm is not None else courses()):
        out.append({"s": tmin(m["start"]) - CLASS_BUFFER, "e": tmin(m["end"]) + CLASS_BUFFER, "what": f"{m['course']} {m['name']}", "kind": "class",
                    "time": f"{m['start']}-{m['end']}"})
    if events is None:
        try:
            events = schedule.ics_events(day, expand=True, fetch=_ics_fetch)
        except Exception as e:
            log(f"planner: calendars: {e}")
            events = []
    for ev in events:
        s, e = ev["start"], ev["end"]
        if s.date() != day:
            continue
        out.append({"s": s.hour * 60 + s.minute - EVENT_BUFFER, "e": (e.hour * 60 + e.minute if e.date() == day else 24 * 60) + EVENT_BUFFER,
                    "what": diet.safe(ev["summary"], 40), "kind": "event", "time": f"{s:%H:%M}-{e:%H:%M}"})
    for ln in note_lines(day) if lines is None else lines:
        m = TIMED.match(ln)
        if not m or "#act/sleep" in ln:
            continue
        s, e = int(m[2]) * 60 + int(m[3]), int(m[4]) * 60 + int(m[5])
        out.append({"s": s, "e": e if e > s else 24 * 60, "what": diet.safe(re.sub(r"#\S+", "", m[6]), 40), "kind": "own",
                    "time": f"{m[2]}:{m[3]}-{m[4]}:{m[5]}"})
    return out


# ------------------------------------------------------------------ training
def week_no(day: dt.date, prog: dict) -> int:
    """0 = the intro week (before split_from), then 1, 2, …"""
    try:
        first = as_date(prog.get("split_from"))
    except (TypeError, ValueError):
        return 1
    return 0 if day < first else (day - first).days // 7 + 1


def session_for(day: dt.date, prog: dict) -> tuple[str, dict]:
    rot = (prog.get("rotation") or {}).get("intro" if week_no(day, prog) == 0 else "split") or {}
    key = rot.get(WD[day.weekday()]) or "walk"
    return key, (prog.get("sessions") or {}).get(key) or {"name": key, "rest": True}


def mcp(tool: str, args: dict, timeout: float = 120):
    """One garmin MCP tool call (garmin_mcp.py: its own login, so no race with the bridge)."""
    import garmin_mcp
    return garmin_mcp.mcp_call(tool, args, timeout)


def _sets_cache(aid) -> list | None:
    p = CACHE / "sets" / f"{aid}.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def last_sets(before: dt.date, days: int = 21, fetch: bool = True) -> dict[str, list[dict]]:
    """Garmin exercise key (CATEGORY/NAME) -> the working sets [{reps, kg}] of its most recent strength
    activity before `before`, from the activity archive + get_activity_exercise_sets (cached per activity)."""
    acts = []
    for p in POLL_DIR.glob("activities/*.json"):
        try:
            a = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        t = str(((a.get("activityType") or {}).get("typeKey")) or "")
        day = str(a.get("startTimeLocal") or "")[:10]
        if "strength" in t and day and before - dt.timedelta(days=days) <= dt.date.fromisoformat(day) < before:
            acts.append((day, a["activityId"]))
    out: dict[str, list[dict]] = {}
    for _, aid in sorted(acts, reverse=True):
        sets = _sets_cache(aid)
        if sets is None and fetch:
            try:
                res = mcp("get_activity_exercise_sets", {"activityId": aid})
                sets = (res or {}).get("exerciseSets") or []
                (CACHE / "sets").mkdir(parents=True, exist_ok=True)
                (CACHE / "sets" / f"{aid}.json").write_text(json.dumps(sets), encoding="utf-8")
            except Exception as e:
                log(f"planner: exercise sets {aid}: {e}")
                continue
        per: dict[str, list[dict]] = {}
        for s in sets or []:
            if str(s.get("setType")).upper() != "ACTIVE" or not s.get("exercises"):
                continue
            ex = max(s["exercises"], key=lambda x: x.get("probability") or 0)
            key = f"{ex.get('category')}/{ex.get('name')}"
            w = s.get("weight")
            kg = (w / 1000 if w and w > 500 else w) if isinstance(w, (int, float)) else None
            per.setdefault(key, []).append({"reps": s.get("repetitionCount"), "kg": kg})
        for k, v in per.items():
            out.setdefault(k, v)  # the most recent activity wins
    return out


def next_load(ex: dict, prog: dict, sets: list[dict] | None) -> tuple[float | None, str]:
    """(lb, cue) by double progression: every set at the top of the range → one increment up."""
    lo, hi = (ex.get("reps") or prog.get("reps") or [8, 12])[:2]
    if not sets:
        return None, "find a weight with 3 reps left"
    kgs = [s["kg"] for s in sets if s.get("kg")]
    reps = [s["reps"] or 0 for s in sets]
    if not kgs:
        return None, f"last: {'/'.join(map(str, reps))} reps"
    lb = round(max(kgs) / LB / 2.5) * 2.5
    inc = (prog.get("increments") or {}).get(ex.get("kind"), 5)
    if reps and min(reps) >= hi:
        return lb + inc, f"up from {lb:g} lb ({'/'.join(map(str, reps))})"
    return lb, f"aim {min(hi, (min(reps) if reps else lo) + 1)}+ reps (last {'/'.join(map(str, reps))})"


def workout(day: dt.date, prog: dict, gym: tuple[int, int] | None, sets: dict | None = None) -> dict:
    key, s = session_for(day, prog)
    wk = week_no(day, prog)
    deload = wk > 0 and wk % int(prog.get("deload_every") or 6) == 0
    w = {"session": key, "name": s.get("name", key), "focus": s.get("focus", ""), "week": wk, "deload": deload, "light": False,
         "start": tstr(gym[0]) if gym else None, "end": tstr(gym[1]) if gym else None, "exercises": []}
    if prog.get("session_note") and not s.get("rest"):
        w["note"] = str(prog["session_note"])  # e.g. how you warm up and how long you rest between sets
    if s.get("rest"):
        w.update(rest=True, minutes=s.get("minutes", 30))
        return w
    if s.get("cardio"):
        w["cardio"] = dict(s["cardio"])
    if s.get("mobility"):
        w["mobility"] = s["mobility"]
    exs = prog.get("exercises") or {}
    nsets = int(prog.get("sets") or 3)
    for i, block in enumerate(s.get("blocks") or []):
        for j, eid in enumerate(block):
            ex = exs.get(eid) or {"name": eid}
            row = {"id": eid, "name": ex.get("name", eid), "sets": max(2, round(nsets * 0.6)) if deload else nsets,
                   "superset": f"{chr(65 + i)}{j + 1}"}
            if ex.get("kind") == "hold":
                row["hold_s"] = ex.get("hold_s", 30)
            else:
                lo, hi = (ex.get("reps") or prog.get("reps") or [8, 12])[:2]
                row["reps"] = f"{lo}-{hi}"
                if ex.get("kind") != "bodyweight":
                    g = ex.get("garmin") or []
                    lb, cue = next_load(ex, prog, (sets or {}).get("/".join(g[:2])) if sets is not None else None)
                    row["lb"], row["cue"] = (round(lb * 0.85 / 2.5) * 2.5 if deload and lb else lb), cue
            w["exercises"].append(row)
    return w


# ------------------------------------------------------------------ meals
def servings_for(it: dict) -> list[float]:
    sv = str(it.get("serving") or "").lower()
    if re.search(r"\b(each|ea|slice|piece|pc|patty|sandwich|wrap)\b", sv):
        return [1, 2]
    m = re.search(r"([\d.]+)\s*oz", sv)
    if m and float(m[1]) <= 4:
        return [1, 1.5, 2]
    return [1, 1.5]


def _tiebreak(seed: str, name: str) -> float:
    return int(hashlib.sha1(f"{seed}|{name}".encode()).hexdigest()[:6], 16) / 0xFFFFFF * 0.02


def pick_meal(items: list[dict], kcal_t: float, p_t: float, recent: set[str] | None = None, seed: str = "",
              f_t: float | None = None, c_t: float | None = None) -> list[dict]:
    """A few items (one or two proteins, a starch, a veg, an extra; at most 3 stations) that land near the
    meal's kcal and macro targets. Deterministic; repeats from the last days are penalised."""
    f_t = f_t or kcal_t * 0.26 / 9
    c_t = c_t or max(10.0, (kcal_t - 4 * p_t - 9 * f_t) / 4)
    recent = recent or set()
    uniq, seen = [], set()
    for it in items:
        if it.get("kcal") and it["name"] not in seen:
            seen.add(it["name"])
            uniq.append(it)
    by = lambda r: [i for i in uniq if i.get("role") == r]  # noqa: E731
    prot = sorted(by("protein"), key=lambda i: -(i.get("p", 0) * 4 / i["kcal"]) - i.get("p", 0) / 40)[:8]
    starch = sorted(by("starch"), key=lambda i: abs(i["kcal"] - 220) + 2 * i.get("f", 0))[:6]
    veg = sorted(by("veg"), key=lambda i: i["kcal"])[:5]
    extra = sorted(by("extra"), key=lambda i: -i.get("p", 0))[:4]
    best, best_s = [], float("inf")

    def score(combo):
        k = sum(i["kcal"] * n for i, n in combo)
        p = sum(i.get("p", 0) * n for i, n in combo)
        f = sum(i.get("f", 0) * n for i, n in combo)
        c = sum(i.get("c", 0) * n for i, n in combo)
        st = len({i.get("station") for i, _ in combo})
        s = abs(k - kcal_t) / kcal_t + 2 * max(0.0, p_t - p) / p_t + 0.8 * max(0.0, p - 1.3 * p_t) / p_t
        s += 0.6 * max(0.0, f - 1.2 * f_t) / f_t + 0.5 * max(0.0, c_t - c) / c_t
        s += 0.15 * max(0, st - 2) + 0.05 * len(combo) + (0.12 if len(combo) == 1 else 0)
        s += 0 if any(i.get("role") == "veg" for i, _ in combo) else 0.08
        s += sum(0.25 for i, _ in combo if i["name"] in recent) + sum(_tiebreak(seed, i["name"]) for i, _ in combo)
        return s

    for a in prot or [None]:
        for na in (servings_for(a) if a else [0]):
            for b in [None] + [x for x in prot[:4] if x is not a]:
                for c in [None] + starch:
                    for nc in (servings_for(c) if c else [0]):
                        for v in [None] + veg:
                            for e in [None] + extra:
                                combo = [(i, n) for i, n in ((a, na), (b, 1), (c, nc), (v, 1), (e, 1)) if i]
                                if not combo or len({i.get("station") for i, _ in combo}) > 3:
                                    continue
                                s = score(combo)
                                if s < best_s:
                                    best, best_s = combo, s
    return [{"station": i.get("station"), "name": i["name"], "rec": i.get("rec"), "servings": n,
             **{k: round(i.get(k, 0) * n) for k in ("kcal", "p", "c", "f")}} for i, n in best]


def snack_options(g: dict) -> list[dict]:
    """Goals.md dining.snacks, minus anything the diet filter rejects."""
    return [o for o in (g.get("dining") or {}).get("snacks") or [] if not diet.excluded_name(o.get("name"))]


def pick_snack(options: list[dict], kcal_t: float, p_t: float, recent: dict | None = None) -> list[dict]:
    """One or two snack options near the targets; `recent` ({name: times in the last days}) rotates them."""
    best, best_s = [], float("inf")
    for i, a in enumerate(options):
        for b in [None] + options[i + 1:]:
            combo = [x for x in (a, b) if x]
            k, p = sum(x["kcal"] for x in combo), sum(x["p"] for x in combo)
            s = abs(k - kcal_t) / max(kcal_t, 100) + 1.5 * max(0.0, p_t - p) / max(p_t, 10) + 0.6 * max(0.0, p - 1.5 * p_t) / max(p_t, 10) + 0.1 * len(combo)
            s += sum(0.35 * (recent or {}).get(x["name"], 0) for x in combo)
            if s < best_s:
                best, best_s = combo, s
    return [{"name": diet.safe(x["name"]), "servings": 1, **{k: round(float(x.get(k, 0))) for k in ("kcal", "p", "c", "f")}} for x in best]


def hall_open(day: dt.date, s: int, e: int, g: dict) -> bool:
    d = g.get("dining") or {}
    hours = d.get("hours") or {}
    h = hours.get(WD[day.weekday()]) if day.weekday() >= 5 else hours.get("weekday")
    if h:
        a, b = span(h)
        if s < a or e > b:
            return False
    for c in d.get("closures") or []:
        try:
            lo, hi = (dt.datetime.fromisoformat(str(c[k])) for k in ("from", "to"))
        except (KeyError, ValueError):
            continue
        if dt.datetime.combine(day, dt.time(0)) + dt.timedelta(minutes=s) < hi and lo < dt.datetime.combine(day, dt.time(0)) + dt.timedelta(minutes=e):
            return False
    return True


def menu_items(menu: dict, slot: str, start: int, day: dt.date, g: dict) -> tuple[str | None, list[dict]]:
    """(menu meal name, kept items) for a slot: the meal it maps to that is served at `start`."""
    periods = ((g.get("dining") or {}).get("periods") or {}).get("weekend" if day.weekday() >= 5 else "weekday") or {}
    for name in MENU_FOR.get(slot, ()):
        if name in menu and menu[name]["items"]:
            per = periods.get(name)
            if per and not (span(per)[0] <= start < span(per)[1]):
                continue
            return name, menu[name]["items"]
    return None, []


def recent_snacks(day: dt.date, n: int = 3) -> dict[str, int]:
    """Snack option name → how often it was planned in the `n` days before `day`."""
    out: dict[str, int] = {}
    for k in range(1, n + 1):
        for m in read_plan(day - dt.timedelta(days=k)).get("meals") or []:
            if m.get("slot") == "snack":
                for p in m.get("picks") or []:
                    out[p.get("name")] = out.get(p.get("name"), 0) + 1
    return out


def recent_names(day: dt.date, n: int = 2) -> set[str]:
    out = set()
    for k in range(1, n + 1):
        fm = read_plan(day - dt.timedelta(days=k))
        for m in fm.get("meals") or []:
            out |= {p.get("name") for p in m.get("picks") or [] if p.get("rec")}
    return out


# ------------------------------------------------------------------ the plan
def plan_path(day: dt.date) -> Path:
    return PLANS / f"{day.isoformat()}.md"


def read_plan(day: dt.date) -> dict:
    p = plan_path(day)
    return read_frontmatter(p)[0] if p.exists() else {}


def first_commitment(day: dt.date, g: dict, cfm: dict, b: list[dict]) -> int | None:
    """Minutes of the day's first fixed thing: the gym window (unless a class or event clashes) or a class/event."""
    wins, brk = (g.get("gym") or {}).get("windows") or {}, on_break(day, cfm)
    win = wins.get("break") if brk and wins.get("break") else wins.get(WD[day.weekday()]) if day.weekday() >= 5 else wins.get("weekday")
    starts = [x["s"] for x in b if x["kind"] in ("class", "event")]
    if win:
        gs, ge = span(win)
        if not any(overlaps(gs, ge, x["s"] + 10, x["e"] - 10) for x in b if x["kind"] in ("class", "event")):
            starts.append(gs)
    return min(starts) if starts else None


def wake_for(day: dt.date, g: dict, cfm: dict, b: list[dict]) -> tuple[int, str]:
    """Wake time (minutes) from Goals `sleep:`: first commitment − prep_min, clamped to earliest/latest_wake."""
    sc = g.get("sleep") or {}
    lo, hi = tmin(sc.get("earliest_wake") or "05:00"), tmin(sc.get("latest_wake") or "08:00")
    fc = first_commitment(day, g, cfm, b)
    if fc is None:
        return hi, "nothing fixed: latest_wake"
    w = fc - int(sc.get("prep_min") or 30)
    why = f"first at {tstr(fc)} − {int(sc.get('prep_min') or 30)} min"
    return min(max(w, lo), hi), why + (" (clamped)" if not lo <= w <= hi else "")


def sleep_blocks(day: dt.date, g: dict, cfm: dict, b: list[dict], b_next: list[dict]) -> tuple[list[dict], list[str]]:
    """The wake block (ends at the wake time) and the wind-down (starts at bedtime). They are ordinary blocks,
    so dragging or resizing either one in the calendar moves it; a wake-up light can be driven from them."""
    sc = g.get("sleep") or {}
    wake, why = wake_for(day, g, cfm, b)
    nxt, _ = wake_for(day + dt.timedelta(days=1), g, cfm, b_next)
    bed = nxt + 24 * 60 - round(float(sc.get("target_h") or 7) * 60) - int(sc.get("latency_min") or 30)
    lo, hi = tmin(sc.get("bed_earliest") or "21:00"), tmin(sc.get("bed_latest") or "23:30")
    notes = [f"wake {tstr(wake)} ({why})"]
    if not lo <= bed <= hi:
        notes.append(f"bed {tstr(min(max(bed, lo), hi))} (clamped from {tstr(bed % (24 * 60))} for wake {tstr(nxt)} tomorrow)")
    bed = min(max(bed, lo), hi)
    wf, bf = max(5, int(sc.get("wake_fade") or 30)), max(5, int(sc.get("bed_fade") or 20))
    return [{"id": "wake", "start": tstr(wake - wf), "end": tstr(wake), "text": f"🌅 Wake up, {tstr(wake)}", "tag": "sleep"},
            {"id": "wind-down", "start": tstr(bed), "end": tstr(min(bed + bf, 24 * 60 - 1)), "text": "🌙 Wind-down",
             "tag": "sleep"}], notes


def wake_after(asleep: dt.datetime, day: dt.date, g: dict, cfm: dict, b: list[dict]) -> tuple[dt.datetime, str]:
    """The wake time once you are actually in bed: as late as `day`'s schedule allows (wake_for), but no more than
    `max_h` after falling asleep and no earlier than earliest_wake. A night shorter than `target_h` is named."""
    sc = g.get("sleep") or {}
    m, why = wake_for(day, g, cfm, b)
    w = dt.datetime.combine(day, dt.time(m // 60, m % 60))
    cap = (asleep + dt.timedelta(hours=float(sc.get("max_h") or 9))).replace(second=0, microsecond=0)
    if cap < w:
        w, why = cap, f"{float(sc.get('max_h') or 9):g} h after falling asleep"
    lo = dt.datetime.combine(day, dt.time(*divmod(tmin(sc.get("earliest_wake") or "05:00"), 60)))
    if w < lo:
        w, why = lo, "earliest_wake"
    h, target = (w - asleep).total_seconds() / 3600, float(sc.get("target_h") or 7)
    return w, f"{why}; asleep ~{asleep:%H:%M} → {h:.1f} h" + (f", {target - h:.1f} h short of {target:g} h" if h < target else "")


def bed_moved(night: dict, morning: dict, at: dt.datetime, wake: dt.datetime, why: str, g: dict) -> None:
    """Record a lights-out at `at` on the night's plan (wind-down moved there, the plan as it stood kept once in
    `sleep_plan`, so planned and actual can be compared later) and the recomputed wake block on the morning's plan. Blocks marked
    `by: lights-out` survive the evening redraft (plan_day)."""
    sc = g.get("sleep") or {}
    bf, wf = max(5, int(sc.get("bed_fade") or 20)), max(5, int(sc.get("wake_fade") or 30))
    day = wake.date() - dt.timedelta(days=1)
    wd = next((x for x in night.get("blocks") or [] if x.get("id") == "wind-down"), None)
    wk = next((x for x in morning.get("blocks") or [] if x.get("id") == "wake"), None)
    if "sleep_plan" not in night:
        night["sleep_plan"] = {
            "bed": f"{day}T{tstr(tmin(wd['start']))}" if wd and "wind-down" not in (night.get("dropped") or []) else None,
            "wake": f"{wake.date()}T{tstr(tmin(wk['end']))}" if wk and "wake" not in (morning.get("dropped") or []) else None}
    night["slept"] = {"lights_out": at.isoformat(timespec="minutes")}
    if at.date() == day:  # after midnight the block stays where it was planned: a block can't cross into the next day
        if wd is None:
            wd = {"id": "wind-down", "tag": "sleep"}
            night.setdefault("blocks", []).append(wd)
        s = at.hour * 60 + at.minute
        wd.update(start=tstr(s), end=tstr(min(s + bf, 24 * 60 - 1)), text="🌙 Wind-down", by="lights-out")
        night["dropped"] = [x for x in night.get("dropped") or [] if x != "wind-down"]
    if wk is None:
        wk = {"id": "wake", "tag": "sleep"}
        morning.setdefault("blocks", []).append(wk)
    w = wake.hour * 60 + wake.minute
    wk.update(start=tstr(max(w - wf, 0)), end=tstr(w), text=f"🌅 Wake up, {tstr(w)}", by="lights-out",
              note=f"Lights out {at:%H:%M}. {why}")


def draft(day: dt.date, g: dict, *, prog: dict | None = None, cfm: dict | None = None, menu: dict | None = None,
          busy_: list[dict] | None = None, sets: dict | None = None, offline: bool = False) -> dict:
    """A fresh plan for `day` (frontmatter dict, no file written)."""
    prog = program() if prog is None else prog
    cfm = courses() if cfm is None else cfm
    weekend, brk = day.weekday() >= 5, on_break(day, cfm)
    b = busy(day, cfm) if busy_ is None else busy_
    fixed = [(x["s"], x["e"]) for x in b if x["kind"] in ("class", "event")]
    soft = [(x["s"], x["e"]) for x in b]
    dcfg, daycfg, gcfg = g.get("dining") or {}, g.get("day") or {}, g.get("gym") or {}
    slots = (dcfg.get("slots") or {}).get("weekend" if weekend or brk else "weekday") or {}
    blocks, meals, problems, taken = [], [], [], []

    def block(id_, s, e, text, tag):
        blocks.append({"id": id_, "start": tstr(s), "end": tstr(e), "text": text, "tag": tag})
        taken.append((s, e))

    # the morning check (Goals day.bp_am), then the gym
    if daycfg.get("bp_am"):
        am = tmin(daycfg["bp_am"])
        block("bp-am", am - 5, am + 5, str(daycfg.get("bp_am_text") or "🩺 Weigh-in and blood pressure"), "wellness/bp")
    wins = gcfg.get("windows") or {}
    win = wins.get("break") if brk and wins.get("break") else wins.get(WD[day.weekday()]) if weekend else wins.get("weekday")
    gym = None
    if win:
        gs, ge = span(win)
        clash = [x["what"] for x in b if x["kind"] in ("class", "event") and overlaps(gs, ge, x["s"] + 10, x["e"] - 10)]
        if clash:
            problems.append(f"gym skipped: {', '.join(clash)}")
        else:
            gym = (gs, ge)
    w = workout(day, prog, gym, sets)
    if gym:
        if w.get("rest"):
            gym = (gym[0], gym[0] + int(w.get("minutes", 30)))
        taken.append(gym)
    if gym and brk:
        problems.append("break week: check the gym's holiday hours")
    # weekday mornings: getting ready, then breakfast (from Goals day.weekday_morning)
    ready_end = None
    if not weekend and not brk:
        for x in daycfg.get("weekday_morning") or []:
            if x.get("from") and "breakfast" not in str(x.get("what", "")).lower():
                block("ready", tmin(x["from"]), tmin(x["to"]), f"🚿 {str(x.get('what', 'get ready')).capitalize()}", str(x.get("tag", "#act/wellness")).lstrip("#").removeprefix("act/"))
                ready_end = tmin(x["to"])
    meal_min = int(dcfg.get("meal_minutes") or 45)
    want = []  # (id, slot kind, window, at, minutes)
    if weekend or brk:
        pre = (slots.get("pre_gym") or {}).get(WD[day.weekday()])
        if pre and gym and not brk:
            want.append(("pre-gym", "snack", (tmin(pre), gym[0]), tmin(pre), 15))
        br = (slots.get("brunch") or {}).get(WD[day.weekday()]) or "10:00"
        want.append(("brunch", "brunch", (tmin(br), tmin(br) + 120), tmin(br), meal_min))
        if slots.get("lunch"):
            want.append(("lunch", "lunch", span(slots["lunch"]), tmin(slots.get("lunch_at") or span(slots["lunch"])[0]), meal_min))
    else:
        bf = next((x for x in daycfg.get("weekday_morning") or [] if "breakfast" in str(x.get("what", "")).lower()), None)
        s0 = tmin(bf["from"]) if bf else (ready_end or 7 * 60 + 55) + 10
        want.append(("breakfast", "breakfast", (s0, s0 + meal_min), s0, meal_min))
        want.append(("lunch", "lunch", span(slots.get("lunch") or "11:00-14:30"), tmin(slots.get("lunch_at") or "12:00"), meal_min))
        want.append(("snack-1", "snack", span(slots.get("snack") or "15:00-16:30"), tmin(slots.get("snack_at") or "15:30"), 15))
    want.append(("dinner", "dinner", span(slots.get("dinner") or "17:00-20:00"), tmin(slots.get("dinner_at") or "18:00"), meal_min))

    # targets: Goals.md, minus rest_day_cut_kcal (default 250) of carbs on a rest day (no lifting or cardio)
    t = dict(g["targets"])
    if w.get("rest") or not gym:
        cut = float(g.get("rest_day_cut_kcal", 250))
        t["kcal"] -= cut
        t["carbs"] = max(0.0, t["carbs"] - round(cut / 4))
    split = dcfg.get("split") or {}
    pmeal = float(dcfg.get("protein_per_meal") or 35)
    menu = {} if brk else (diet.compact(menus.menu(day, offline=offline)) if menu is None else menu)
    recent, snacks_seen = recent_names(day), recent_snacks(day)
    planned_k = planned_p = 0.0
    for id_, kind, window, at, dur in want:
        placed = place(window, at, dur, fixed + taken + ([] if kind == "breakfast" else soft))
        if not placed:
            problems.append(f"{id_}: no free {dur} min in {tstr(window[0])}-{tstr(window[1])}")
            continue
        s, e, short = placed
        if short:
            problems.append(f"{id_}: only {e - s} min free")
        taken.append((s, e))
        meal = {"id": id_, "slot": kind, "start": tstr(s), "end": tstr(e)}
        share = float(split.get(id_, split.get(kind, 0.15 if kind == "snack" else 0.3)))
        if kind == "snack":
            meal.update(where="home" if id_ == "pre-gym" else "packed", picks=pick_snack(snack_options(g), t["kcal"] * share,
                                                              max(15.0, t["protein"] - pmeal * 3) if id_ != "pre-gym" else 20.0, snacks_seen))
        else:
            mname, items = menu_items(menu, kind, s, day, g) if hall_open(day, s, e, g) else (None, [])
            if items:
                meal.update(where=HALL, menu=mname, picks=pick_meal(items, t["kcal"] * share, pmeal, recent, f"{day}|{id_}",
                                                                    t["fat"] * share, t["carbs"] * share))
                recent |= {p["name"] for p in meal["picks"]}
            else:
                meal.update(where="off-campus", picks=pick_snack(dcfg.get("fallback") or [{"name": "high-protein meal", "kcal": 700, "p": 40, "c": 70, "f": 20}],
                                                                t["kcal"] * share, pmeal)[:1])
                problems.append(f"{id_}: hall closed or no menu, off-campus fallback")
        planned_k += sum(p["kcal"] for p in meal["picks"])
        planned_p += sum(p["p"] for p in meal["picks"])
        meals.append(meal)
    # a late snack when the day is short of kcal or protein
    if not (weekend or brk) and (t["kcal"] - planned_k > 250 or t["protein"] - planned_p > 15) and slots.get("late_snack"):
        placed = place(span(slots["late_snack"]), span(slots["late_snack"])[0], 15, fixed + taken + soft, 15)
        if placed:
            s, e, _ = placed
            meals.append({"id": "snack-2", "slot": "snack", "start": tstr(s), "end": tstr(e), "where": "packed",
                          "picks": pick_snack(snack_options(g), t["kcal"] - planned_k, max(10.0, t["protein"] - planned_p))})
    if daycfg.get("bp_pm"):
        pm = tmin(daycfg["bp_pm"])
        block("bp-pm", pm, pm + 5, str(daycfg.get("bp_pm_text") or "🩺 Blood pressure"), "wellness/bp")
    if g.get("sleep"):
        b_next = busy(day + dt.timedelta(days=1), cfm) if busy_ is None else []
        sb, notes = sleep_blocks(day, g, cfm, b, b_next)
        blocks.extend(sb)
        problems.extend(f"sleep: {n}" for n in notes[1:])
    return {"generator": "health", "type": "health-plan", "date": day, "status": "auto", "week": week_no(day, prog),
            "targets": {k: round(v) for k, v in t.items()}, "workout": w, "meals": sorted(meals, key=lambda m: m["start"]),
            "blocks": blocks, "problems": problems}


KEEP = ("dropped", "pushed", "steer_log", "applied", "groceries", "slept", "sleep_plan")


def plan_day(day: dt.date, g: dict, reset: bool = False, **kw) -> dict:
    """Draft `day` and merge with its plan file: an `auto` (or reset) plan is replaced; a `reviewed` or
    `steered` one keeps its workout and meals, gets fresh loads for exercises without one, and a meal that a
    new class or event now overlaps moves to the drafted time."""
    old = read_plan(day)
    new = draft(day, g, **kw)
    if old and not reset and old.get("status") in ("reviewed", "steered"):
        merged = {**new, **{k: old[k] for k in ("status", "targets", "workout", "meals", "blocks") if old.get(k)}}
        have = {x.get("id") for x in merged["blocks"]}
        merged["blocks"] = merged["blocks"] + [x for x in new["blocks"] if x["id"] in ("wake", "wind-down") and x["id"] not in have]
        loads = {e["id"]: e for e in (new["workout"].get("exercises") or [])}
        for e in (merged["workout"] or {}).get("exercises") or []:
            if not e.get("lb_fixed") and e.get("id") in loads:  # lb_fixed: a load chosen by hand
                e["lb"], e["cue"] = loads[e["id"]].get("lb"), loads[e["id"]].get("cue")
        b = [x for x in busy(day) if x["kind"] in ("class", "event")]
        drafted = {m["id"]: m for m in new["meals"]}
        for m in merged["meals"]:
            try:
                s, e = tmin(m["start"]), tmin(m["end"])
            except (KeyError, ValueError):
                continue
            clash = [x["what"] for x in b if overlaps(s, e, x["s"], x["e"])]
            if clash and m.get("id") in drafted:
                m["start"], m["end"] = drafted[m["id"]]["start"], drafted[m["id"]]["end"]
                new["problems"].append(f"{m['id']} moved to {m['start']}: {', '.join(clash)}")
        merged["problems"] = new["problems"]
        new = merged
    elif old and not reset and old.get("groceries"):  # bought for: keep the snacks, take the drafted times
        kept = {m["id"]: m for m in old.get("meals") or [] if m.get("slot") == "snack"}
        for m in new["meals"]:
            if m.get("slot") == "snack" and m["id"] in kept:
                m["picks"], m["where"] = kept[m["id"]].get("picks") or [], kept[m["id"]].get("where", m.get("where"))
    for k in KEEP:
        if old.get(k) and not (reset and k in ("dropped",)):
            new[k] = old[k]
    held = {x["id"]: x for x in old.get("blocks") or [] if x.get("by") == "lights-out"}  # set at lights-out (bed_moved)
    if held and not reset:
        new["blocks"] = [held.get(x.get("id"), x) for x in new.get("blocks") or []]
        new["blocks"] += [x for i, x in held.items() if i not in {y.get("id") for y in new["blocks"]}]
    if reset:
        new["status"] = "auto"
    return new


# ------------------------------------------------------------------ validate + render
def validate(day: dt.date, plan: dict, g: dict, menu: dict | None = None) -> list[str]:
    """Re-check a plan in place: times parse, menu picks exist on that day's menu and pass the diet
    filter (their numbers are recomputed from the label); bad picks are dropped."""
    problems = []
    raw = None
    for m in plan.get("meals") or []:
        try:
            s, e = tmin(m["start"]), tmin(m["end"])
            assert e > s
        except (KeyError, ValueError, AssertionError, AttributeError):
            problems.append(f"{m.get('id')}: bad time {m.get('start')}-{m.get('end')}")
            continue
        if m.get("where") == HALL and not hall_open(day, s, e, g):
            problems.append(f"{m['id']}: the hall is closed at {m['start']}")
        keep = []
        for p in m.get("picks") or []:
            n = float(p.get("servings") or 1)
            if p.get("rec"):
                if raw is None:
                    raw = menus.menu(day) if menu is None else menu
                hit = next((it for its in raw.values() for it in its if it.get("rec") == p["rec"]), None)
                if not hit:
                    problems.append(f"{m['id']}: dropped {diet.safe(p.get('name'))} (not on the {day} menu)")
                    continue
                why = diet.excluded(hit)
                if why:
                    problems.append(f"{m['id']}: dropped {hit['name']} ({why})")
                    continue
                keep.append({"station": hit.get("station"), "name": hit["name"], "rec": hit["rec"], "servings": n,
                             **{k: round((hit.get(k) or 0) * n) for k in ("kcal", "p", "c", "f")}})
            else:
                why = diet.excluded_name(p.get("name"))
                if why:
                    problems.append(f"{m['id']}: dropped {diet.safe(p.get('name'))} ({why})")
                    continue
                keep.append({"name": diet.safe(p.get("name")), "servings": n,
                             **{k: max(0, round(float(p.get(k) or 0))) for k in ("kcal", "p", "c", "f")}})
        if not keep and m.get("picks") and m.get("slot") == "snack":  # everything dropped: another snack option
            k0, p0 = sum(float(x.get("kcal") or 0) for x in m["picks"]), sum(float(x.get("p") or 0) for x in m["picks"])
            keep = pick_snack(snack_options(g), k0, p0)
            problems.append(f"{m['id']}: replaced with {', '.join(x['name'] for x in keep)}")
        m["picks"] = keep
    for x in [plan.get("workout") or {}] + (plan.get("blocks") or []):
        if x.get("start"):
            try:
                assert tmin(x["end"]) > tmin(x["start"])
            except (KeyError, ValueError, AssertionError):
                problems.append(f"{x.get('id', 'gym')}: bad time {x.get('start')}-{x.get('end')}")
    return problems


def totals(plan: dict) -> dict:
    t = {k: 0 for k in ("kcal", "p", "c", "f")}
    for m in plan.get("meals") or []:
        for p in m.get("picks") or []:
            for k in t:
                t[k] += p.get(k) or 0
    return t


def short(name: str, limit: int = 26) -> str:
    n = re.split(r"\s+(?:with|w/)\s+|\s*\(", str(name), maxsplit=1)[0].strip()
    if len(n) > limit:
        n = n[:limit].rsplit(" ", 1)[0]
    return re.sub(r"[,\s]+(and|&)?$", "", n)


def where_label(where) -> str:
    return {HALL: f" @ {HALL}", "off-campus": " (off campus)", "packed": " (packed)", "home": " (at home)"}.get(where, "")


def pack_note(plan: dict, g: dict | None = None) -> str:
    """" · 🎒 pack: …" for the getting-ready block: the day's packed snacks, and the ice pack when one is cold."""
    picks = [p for m in plan.get("meals") or [] if m.get("where") == "packed" and m.get("id") not in (plan.get("dropped") or [])
             for p in m.get("picks") or []]
    if not picks:
        return ""
    cold = any(b.get("cold") for p in picks for b in (snack_option(p.get("name"), g) or {}).get("buy") or [])
    return " · 🎒 pack: " + ", ".join(diet.safe(p.get("name")) for p in picks) + (" + the ice pack" if cold else "")


def snack_option(name, g: dict | None = None) -> dict | None:
    """The Goals.md snack option a pick came from (by name; older plans may carry a parenthesised variant)."""
    if g is None:
        g = read_frontmatter(GOALS)[0] if GOALS.exists() else {}
    key = lambda n: re.sub(r"\s*\(.*?\)", "", str(n or "")).strip().lower()  # noqa: E731
    return next((o for o in (g.get("dining") or {}).get("snacks") or [] if key(o.get("name")) == key(name)), None)


def phone_blocks(plan: dict) -> list[dict]:
    """The plan's blocks for the phone calendar (gcal.py): a short title and the details in the description;
    dropped blocks are left out."""
    dropped, out = set(plan.get("dropped") or []), []
    w = plan.get("workout") or {}
    if w.get("start") and w.get("end") and "gym" not in dropped:
        rows = []
        if w.get("cardio"):
            c = w["cardio"]
            rows.append(f"{c.get('minutes')} min zone {c.get('zone', 2)} ({c.get('how', 'any machine')})")
        for e in w.get("exercises") or []:
            reps = f"{e['hold_s']} s" if e.get("hold_s") else str(e.get("reps", "8-12")).replace("-", "–")
            load = f" @ {e['lb']:g} lb" if e.get("lb") else ""
            rows.append(f"{e.get('superset', '')} {e.get('name')}: {e.get('sets')} × {reps}{load}" + (f" ({e['cue']})" if e.get("cue") else ""))
        if w.get("mobility"):
            rows.append(f"{w['mobility']} min mobility")
        if w.get("note") and not w.get("rest"):
            rows += ["", str(w["note"])]
        title = ("🚶 " if w.get("rest") else "🏋 Gym — ") + str(w.get("name")) + (" (light)" if w.get("light") else "") + (" (deload)" if w.get("deload") else "")
        out.append({"id": "gym", "start": w["start"], "end": w["end"], "summary": title, "description": "\n".join(rows)})
    for m in plan.get("meals") or []:
        if m.get("id") in dropped or not m.get("start"):
            continue
        picks = m.get("picks") or []
        k, p = sum(x.get("kcal") or 0 for x in picks), sum(x.get("p") or 0 for x in picks)
        icon, label = ("🥤", "Snack") if m.get("slot") == "snack" else ("🍽", str(m.get("slot", "meal")).capitalize())
        where = where_label(m.get("where"))
        rows = [f"• {diet.safe(x.get('name'))}" + (f" ×{x['servings']:g}" if float(x.get("servings") or 1) != 1 else "")
                + (f" ({x['station']})" if x.get("station") else "") + f" · {x.get('kcal')} kcal · {x.get('p')} g P" for x in picks]
        rows += [x for x in (m.get("note"),) if x]
        out.append({"id": m["id"], "start": m["start"], "end": m["end"], "summary": f"{icon} {label}{where} · {k} kcal · {p} g P",
                    "description": "\n".join(rows)})
    for b in plan.get("blocks") or []:
        if b.get("id") not in dropped and b.get("start"):
            out.append({"id": b["id"], "start": b["start"], "end": b["end"], "summary": diet.safe(b.get("text"), 80),
                        "description": pack_note(plan).removeprefix(" · ") if b["id"] == "ready" else str(b.get("note") or "")})
    for x in out:  # YAML 1.1 may hand back an unquoted 12:30 as 750
        x["start"], x["end"] = tstr(tmin(x["start"])), tstr(tmin(x["end"]))
    return out


def set_time(plan: dict, id_: str, s: str, e: str) -> None:
    if id_ == "gym" and plan.get("workout"):
        plan["workout"]["start"], plan["workout"]["end"] = s, e
    for x in (plan.get("meals") or []) + (plan.get("blocks") or []):
        if x.get("id") == id_:
            x["start"], x["end"] = s, e


def body(day: dt.date, plan: dict) -> str:
    t, tot, w = plan.get("targets") or {}, totals(plan), plan.get("workout") or {}
    out = [f"# 🗓 {day:%A} {day.day} {day:%B}", "",
           f"**Targets** {t.get('kcal', '–')} kcal · P {t.get('protein', '–')} g · planned {tot['kcal']} kcal · P {tot['p']} g · C {tot['c']} g · F {tot['f']} g", ""]
    if w:
        head = f"## 🏋 {w.get('start') or '–'}–{w.get('end') or '–'} {w.get('name')}"
        out += [head + (" (light)" if w.get("light") else "") + (" · deload" if w.get("deload") else ""), ""]
        if w.get("focus"):
            out += [f"_{w['focus']}_", ""]
        if w.get("cardio"):
            c = w["cardio"]
            out += [f"- {c.get('minutes')} min zone {c.get('zone', 2)} ({c.get('how', 'any machine')})"]
        if w.get("exercises"):
            out += ["| | Exercise | Sets × reps | Load |", "|---|---|---|---|"]
            for e in w["exercises"]:
                reps = f"{e['sets']} × {e['hold_s']} s" if e.get("hold_s") else f"{e.get('sets')} × {e.get('reps', '8-12').replace('-', '–')}"
                load = f"{e['lb']:g} lb" if e.get("lb") else ("bodyweight" if not e.get("cue") else "")
                cue = e.get("cue") or ""
                out.append(f"| {e.get('superset', '')} | {diet.safe(e.get('name'), 40)} | {reps} | {' · '.join(x for x in (load, cue) if x)} |")
        if w.get("mobility"):
            out += [f"- {w['mobility']} min mobility"]
        if w.get("note") and not w.get("rest"):
            out += ["", diet.safe(w["note"], 200)]
        out.append("")
    out += ["## 🍽 Meals", ""]
    for m in plan.get("meals") or []:
        k, p = sum(x.get("kcal") or 0 for x in m.get("picks") or []), sum(x.get("p") or 0 for x in m.get("picks") or [])
        where = {"grab-and-go": "grab-and-go", "off-campus": "off campus", "packed": "packed from home", "home": "at home"}.get(m.get("where"), m.get("where") or "")
        out.append(f"- **{m.get('start')}–{m.get('end')} {str(m.get('slot', '')).capitalize()}** ({where}) · {k} kcal · {p} g P" + (f" · {m['note']}" if m.get("note") else "")
                   + (" · _dropped_" if m.get("id") in (plan.get("dropped") or []) else ""))
        for x in m.get("picks") or []:
            sv = f" ×{x['servings']:g}" if float(x.get("servings") or 1) != 1 else ""
            out.append(f"  - {diet.safe(x.get('name'))}{sv}" + (f" ({x['station']})" if x.get("station") else "") + f" · {x.get('kcal')} kcal · {x.get('p')} g P")
    out.append("")
    if plan.get("problems"):
        out += ["> [!warning]- Plan notes", *[f"> - {diet.safe(x, 120)}" for x in plan["problems"]], ""]
    if plan.get("steer_log"):
        out += ["> [!note]- Steering", *[f"> - {diet.safe(x, 160)}" for x in plan["steer_log"][-8:]], ""]
    if DV_DIR:
        out += ["```dataviewjs", *dv_view("health-plan", day), "```", ""]
    return "\n".join(out)


def write_plan(day: dt.date, plan: dict) -> bool:
    p = plan_path(day)
    if p.exists():
        fm, _ = read_frontmatter(p)
        if fm and fm.get("generator") != "health":
            log(f"{rel(p)}: not a health plan; left alone")
            return False
    import yaml
    plan = {**plan, "date": day}
    text = "---\n" + yaml.safe_dump(plan, sort_keys=False, allow_unicode=True, default_flow_style=None, width=1000) + "---\n" + body(day, plan)
    if p.exists() and p.read_text(encoding="utf-8") == text:
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return True


def workout_hash(plan: dict) -> str:
    w = plan.get("workout") or {}
    keep = {k: w.get(k) for k in ("name", "start", "end", "light", "deload", "rest", "cardio", "mobility")}
    keep["ex"] = [(e.get("id"), e.get("sets"), e.get("reps"), e.get("hold_s"), e.get("lb")) for e in w.get("exercises") or []]
    return hashlib.sha1(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ groceries
def snack_uses(days: list[dt.date]) -> list[tuple[dt.date, dict, dict]]:
    """(day, meal, pick) for every packed or at-home snack pick of `days` that is not dropped."""
    out = []
    for d in days:
        plan = read_plan(d)
        for m in plan.get("meals") or []:
            if m.get("where") in ("packed", "home") and m.get("id") not in (plan.get("dropped") or []):
                out += [(d, m, p) for p in m.get("picks") or []]
    return out


def consolidate(days: list[dt.date], g: dict, stock: dict | None = None) -> list[tuple[dt.date, str]]:
    """Before the list is written: a snack planned once that needs an item nothing else that week uses (a
    loaf for one sandwich, a lone banana) is swapped for the nearest snack already on the list, so every
    pack bought gets used. Steered days and items left from the last shop (`stock`) count as fixed."""
    changes = []
    for _ in range(10):
        uses = snack_uses(days)
        count: dict[str, int] = {}
        users: dict[str, set] = {}
        for _d, _m, p in uses:
            o = snack_option(p.get("name"), g)
            if o:
                count[o["name"]] = count.get(o["name"], 0) + 1
                for b in o.get("buy") or []:
                    users.setdefault(b["item"], set()).add(o["name"])
        lonely = lambda o: count.get(o["name"], 0) == 1 and any(  # noqa: E731
            len(users.get(b["item"], ())) == 1 and not (stock or {}).get(b["item"]) for b in o.get("buy") or [])
        for d, m, p in uses:
            o = snack_option(p.get("name"), g)
            plan = read_plan(d)
            if not o or not lonely(o) or plan.get("status") == "steered":
                continue
            alts = [x for x in snack_options(g) if x["name"] != o["name"] and count.get(x["name"]) and not lonely(x)]
            if not alts:
                continue
            alt = min(alts, key=lambda x: abs(x["kcal"] - o["kcal"]) / max(o["kcal"], 100) + 1.5 * max(0, o["p"] - x["p"]) / max(o["p"], 10))
            for mm in plan.get("meals") or []:
                if mm.get("id") == m.get("id"):
                    mm["picks"] = [{"name": diet.safe(alt["name"]), "servings": 1, **{k: round(float(alt.get(k, 0))) for k in ("kcal", "p", "c", "f")}}
                                   if x.get("name") == p.get("name") else x for x in mm.get("picks") or []]
            write_plan(d, plan)
            changes.append((d, f"{d:%a %-d}: {o['name']} for {alt['name']}"))
            break
        else:
            return changes
    return changes


def groceries(days: list[dt.date], g: dict, stock: dict | None = None) -> dict:
    """What to buy for the packed and at-home snacks of `days` (Goals.md snack options' `buy`), after what is
    left from the last shop (`stock`, {item: qty}): {"items": [{item, qty, unit, pack, pack_name, keeps, have,
    packs, buy, left, uses: [(day, snack)]}], "unknown": [snack names without a buy list]}."""
    tot: dict[str, dict] = {}
    unknown = []
    for d, _m, p in snack_uses(days):
        o = snack_option(p.get("name"), g)
        if not o or not o.get("buy"):
            unknown.append(diet.safe(p.get("name")))
            continue
        for b in o["buy"]:
            row = tot.setdefault(b["item"], {"item": b["item"], "unit": b.get("unit") or "", "qty": 0.0, "cold": bool(b.get("cold")),
                                             "pack": b.get("pack"), "pack_name": b.get("pack_name"), "keeps": bool(b.get("keeps")), "uses": []})
            row["qty"] += float(b.get("qty") or 1) * float(p.get("servings") or 1)
            row["uses"].append((d, o["name"]))
    items = []
    for row in sorted(tot.values(), key=lambda r: r["item"].lower()):
        have = float((stock or {}).get(row["item"]) or 0) if row["keeps"] else 0.0
        need = max(0.0, row["qty"] - have)
        row["have"] = min(have, row["qty"])
        row["packs"] = -(-need // row["pack"]) if row.get("pack") else None
        row["buy"] = row["packs"] * row["pack"] if row.get("pack") else need
        row["left"] = have + row["buy"] - row["qty"]
        items.append(row)
    return {"items": items, "unknown": sorted(set(unknown))}


def amount(q: float, unit: str = "") -> str:
    """1.5, "cup" → "1½ cups"; 3, "" → "3"."""
    whole, frac = int(q), q - int(q)
    n = (str(whole) if whole or not frac else "") + {0.25: "¼", 0.5: "½", 0.75: "¾"}.get(round(frac, 2), f"{frac:.1f}"[1:] if frac else "")
    return n + (f" {unit}{'s' if unit in ('slice', 'cup', 'bottle') and q > 1 else ''}" if unit else "")


def plural(item: str, n: float) -> str:
    """"Greek yogurt cup (5.3 oz)", 3 → "Greek yogurt cups (5.3 oz)"."""
    if n <= 1:
        return item
    head, sep, tail = item.partition(" (")
    return head + ("" if head.endswith("s") else "s") + sep + tail


def buy_line(r: dict) -> str:
    """"3 Greek yogurt cups (5.3 oz)", "1 case of 12 protein shakes", "" when nothing has to be bought."""
    if r.get("pack"):
        return f"{int(r['packs'])} × {r['pack_name']}" if r["packs"] > 1 else f"1 {r['pack_name']}" if r["packs"] else ""
    return f"{amount(r['buy'])} {plural(r['item'], r['buy'])}" if r["buy"] else ""


def grocery_text(days: list[dt.date], lst: dict, md: bool = False) -> str:
    """The list as you read it: what to buy, which days each item is for, what is left over; then each day's
    snacks. `md` bolds the buy lines (the vault note); the calendar event gets plain text."""
    bold = (lambda s: f"**{s}**") if md else (lambda s: s)  # noqa: E731
    rows, have = [], []
    for r in lst["items"]:
        when = ", ".join(dict.fromkeys(f"{d:%a %-d}" for d, _ in r["uses"]))
        used = amount(r["qty"], r["unit"]) + " used"
        tail = []
        if r["have"]:
            tail.append(f"{amount(r['have'], r['unit'])} already at home")
        if r["left"] > 0:
            tail.append(f"{amount(r['left'], r['unit'])} left over" + (", it keeps for next week" if r["keeps"] else ""))
        note = f"for {when} ({used}" + "".join(f"; {t}" for t in tail) + ")"
        line = buy_line(r)
        (rows if line else have).append(f"- {bold(line)}: {note}" if line else f"- {r['item']}: {note}")
    out = rows or ["- nothing to buy"]
    if have:
        out += ["", "Already at home:", *have]
    if lst["unknown"]:
        out += ["", "Not on the list (no ingredients in Goals.md): " + ", ".join(lst["unknown"])]
    snacks = []
    for d in days:
        ms = [m for dd, m, _ in snack_uses([d]) if dd == d]
        line = "; ".join(f"{m['start']} " + " + ".join(p.get("name") for p in m.get("picks") or []) + (", at home" if m.get("where") == "home" else "")
                         for m in dict((id(m), m) for m in ms).values())
        snacks.append(f"- {d:%a %-d}: {line or 'no packed snack'}")
    return "\n".join(out + ["", "Each day:", *snacks])
