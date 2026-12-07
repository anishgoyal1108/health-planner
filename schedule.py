"""Busy time: what the planner has to work around on a day.

Three sources, each optional:
  • a timetable note (TIMETABLE_FILE): recurring meetings between two dates, with breaks. Mine is my
    course schedule, which is why the keys are `semester` and `courses` (see examples/Timetable.md);
  • calendar feeds: the ICS URLs the Day Planner plugin is configured with, plus any in ICS_URLS.
    A feed whose name is in ICS_SKIP is never read; that is how the calendar this tool writes itself
    stays out of its own input;
  • the timed task lines under the daily note's planner heading (PLANNER_HEADING).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.request
from zoneinfo import ZoneInfo

from common import read_frontmatter, vault_path
from config import list_setting, setting, zone_name

TIMETABLE = vault_path("TIMETABLE_FILE", "Timetable.md")
PLANNER_CFG = vault_path("DAY_PLANNER_CONFIG", ".obsidian/plugins/obsidian-day-planner/data.json")
PLANNER_HEADING = setting("PLANNER_HEADING", "Day planner")
ICS_SKIP = set(list_setting("ICS_SKIP", "health"))
TZ = ZoneInfo(zone_name())
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def timetable() -> dict:
    return read_frontmatter(TIMETABLE)[0] if TIMETABLE.exists() else {}


def meetings_for(day: dt.date, fm: dict | None = None) -> list[dict]:
    """The timetable's meetings on `day`: [{start, end, tag, course, name}] from each course's
    meeting_days + time and its extra_meetings (a slot with `dates` meets only on those days), from
    semester.start to classes_end, outside the breaks. `name` is the exam that day, else "lecture"."""
    fm = timetable() if fm is None else fm
    sem = fm.get("semester") or {}
    iso, d = (lambda v: str(v or "")[:10]), day.isoformat()
    last = iso(sem.get("classes_end") or sem.get("end"))
    if (sem.get("start") and d < iso(sem["start"])) or (last and d > last):
        return []
    if any(iso(b.get("from")) <= d <= iso(b.get("to")) for b in sem.get("breaks") or []):
        return []
    out = []
    for c in fm.get("courses") or []:
        slots = [{"days": c.get("meeting_days"), "time": c.get("time"), "dates": c.get("dates")}]
        for sl in slots + list(c.get("extra_meetings") or []):
            m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", str(sl.get("time") or "").strip())
            meets = d in [iso(x) for x in sl["dates"]] if sl.get("dates") else WEEKDAYS[day.weekday()] in (sl.get("days") or [])
            if not m or not meets:
                continue
            exam = next((x.get("name") for x in c.get("exams") or [] if iso(x.get("date")) == d), None)
            out.append({"start": f"{int(m[1]):02d}:{m[2]}", "end": f"{int(m[3]):02d}:{m[4]}", "tag": c.get("tag"),
                        "course": c["name"], "name": exam or "lecture"})
    return out


# ------------------------------------------------------------------ calendar feeds
def _parse_dt(line: str):
    m = re.match(r"DT(?:START|END)(?:;TZID=([^:;]+))?(?:;VALUE=DATE)?:(\d{8})(?:T(\d{6})(Z?))?", line)
    if not m:
        return None
    tz, d, t, z = m.groups()
    if not t:
        return ("allday", dt.date(int(d[:4]), int(d[4:6]), int(d[6:])))
    v = dt.datetime(int(d[:4]), int(d[4:6]), int(d[6:]), int(t[:2]), int(t[2:4]), int(t[4:]))
    v = v.replace(tzinfo=ZoneInfo("UTC") if z else ZoneInfo(tz) if tz else TZ).astimezone(TZ)
    return ("dt", v)


def _dts(line: str) -> list:
    """Every datetime on an EXDATE / RECURRENCE-ID line (comma-separated values share the TZID)."""
    head, _, vals = line.partition(":")
    return [p for v in vals.split(",") if (p := _parse_dt(f"DTSTART{head[head.find(';'):] if ';' in head else ''}:{v}"))]


def fetch_ics(url: str) -> str:
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def feeds() -> list[dict]:
    """[{name, url}]: Day Planner's calendars, then ICS_URLS (whitespace-separated)."""
    try:
        cals = list(json.loads(PLANNER_CFG.read_text(encoding="utf-8")).get("icals") or [])
    except Exception:
        cals = []
    return cals + [{"name": "", "url": u} for u in setting("ICS_URLS").split()]


def ics_events(day: dt.date, expand: bool = False, fetch=fetch_ics) -> list[dict]:
    """The timed events on `day` from the calendar feeds: [{start, end, summary, cal}] (aware datetimes,
    local time). With `expand`, weekly and other RRULEs are expanded (EXDATEs and moved or cancelled
    occurrences honoured; needs python-dateutil); without it only one-off events count."""
    out = []
    for cal in feeds():
        if str(cal.get("name", "")).strip().lower() in ICS_SKIP:
            continue  # the planner writes its own blocks there: reading it back would double every block
        try:
            text = re.sub(r"\r?\n[ \t]", "", fetch(cal["url"]))
        except Exception:
            continue
        evs = []
        for ev in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
            e = {"start": None, "end": None, "summary": "", "rrule": None, "ex": [], "rid": None, "uid": "", "cancelled": False}
            for ln in ev.strip().splitlines():
                if ln.startswith("DTSTART"):
                    e["start"] = _parse_dt(ln)
                elif ln.startswith("DTEND"):
                    e["end"] = _parse_dt(ln)
                elif ln.startswith("SUMMARY:"):
                    e["summary"] = ln[8:].replace("\\,", ",").strip()
                elif ln.startswith("RRULE:"):
                    e["rrule"] = ln[6:]
                elif ln.startswith("EXDATE"):
                    e["ex"] += [v[1] for v in _dts(ln) if v[0] == "dt"]
                elif ln.startswith("RECURRENCE-ID"):
                    e["rid"] = next((v[1] for v in _dts(ln) if v[0] == "dt"), None)
                elif ln.startswith("UID:"):
                    e["uid"] = ln[4:].strip()
                elif ln.strip() == "STATUS:CANCELLED":
                    e["cancelled"] = True
            if e["start"] and e["start"][0] == "dt":
                evs.append(e)
        moved = {(e["uid"], e["rid"]) for e in evs if e["rid"]}
        for e in evs:
            s0 = e["start"][1]
            length = (e["end"][1] - s0) if e["end"] and e["end"][0] == "dt" else dt.timedelta(minutes=30)
            starts = [s0] if s0.date() == day else []
            if expand and e["rrule"] and not e["rid"]:
                try:
                    from dateutil.rrule import rrulestr  # type: ignore
                    lo = dt.datetime.combine(day, dt.time(0), TZ)
                    starts = [s.astimezone(TZ) for s in rrulestr(e["rrule"], dtstart=s0).between(lo, lo + dt.timedelta(days=1), inc=False)
                              if s.astimezone(TZ).date() == day]
                    starts = [s for s in starts if s not in e["ex"] and (e["uid"], s) not in moved] + ([s0] if s0.date() == day and s0 not in starts and s0 not in e["ex"] else [])
                except Exception:
                    pass
            if e["cancelled"]:
                continue
            out += [{"start": s, "end": s + length, "summary": e["summary"], "cal": cal.get("name", "")} for s in starts]
    return out


# ------------------------------------------------------------------ the daily note
def planner_section(text: str) -> tuple[int, int] | None:
    """(start, end) offsets of the body of the note's planner section (the `##` heading that contains
    PLANNER_HEADING), or None."""
    m = re.search(rf"^## [^\n]*{re.escape(PLANNER_HEADING)}[^\n]*\n", text, re.M)
    if not m:
        return None
    end = re.search(r"^## ", text[m.end():], re.M)
    return m.end(), m.end() + end.start() if end else len(text)
