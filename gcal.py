"""Day plans → a Google Calendar of their own, for the phone (reminders, widget) and the watch (its notifications).

Signs in as a service account (HEALTH_GCAL_KEY, default `~/.config/health-planner/gcal-service-account.json`,
created in Google Cloud and given "Make changes to events" on that one calendar only): a JWT signed with its
key, exchanged for an hour-long token. No user sign-in, so nothing expires the way personal OAuth tokens do.
The calendar id is GCAL_CALENDAR_ID (or Goals.md `phone.calendar_id`).

Each plan block is one event tagged with private extended properties `health_date` and `health_id`. The
calendar is where the blocks live (Day Planner can show it as a feed; nothing is written into the daily
note), so the sync is two-way: an event moved on the phone moves the block, a deleted one skips it, and
otherwise the events are made to match the plan. schedule.py never reads this calendar back as busy time
(ICS_SKIP).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import path_setting, zone_name  # noqa: E402

KEY = path_setting("HEALTH_GCAL_KEY", "~/.config/health-planner/gcal-service-account.json")
CACHE = path_setting("HEALTH_CACHE", "~/.cache/health-planner") / "gcal-token.json"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
API = "https://www.googleapis.com/calendar/v3"
TZ = zone_name()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def token() -> str:
    """An access token for the service account (cached until five minutes before it expires)."""
    try:
        c = json.loads(CACHE.read_text())
        if c.get("exp", 0) - 300 > time.time():
            return c["token"]
    except (OSError, ValueError):
        pass
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    k = json.loads(KEY.read_text())
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": k["private_key_id"]}).encode())
    claims = _b64(json.dumps({"iss": k["client_email"], "scope": SCOPE, "aud": k["token_uri"], "iat": now, "exp": now + 3600}).encode())
    key = serialization.load_pem_private_key(k["private_key"].encode(), password=None)
    sig = _b64(key.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()))
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": f"{head}.{claims}.{sig}"}).encode()
    with urllib.request.urlopen(urllib.request.Request(k["token_uri"], data=body), timeout=30) as r:
        res = json.load(r)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(CACHE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"token": res["access_token"], "exp": now + int(res.get("expires_in", 3600))}, f)
    return res["access_token"]


def call(method: str, path: str, params: dict | None = None, body=None):
    url = f"{API}{path}" + (f"?{urllib.parse.urlencode(params, doseq=True)}" if params else "")
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Google Calendar {method} {path.split('/events')[0][-12:]}: {e.code} {e.read()[:200]!r}") from None
    return json.loads(data) if data.strip() else None


def event(day: dt.date, b: dict) -> dict:
    """A plan block {id, start, end, summary, description} as a Calendar event body."""
    at = lambda hm: {"dateTime": f"{day}T{hm}:00", "timeZone": TZ}  # noqa: E731
    return {"summary": b["summary"], "description": b.get("description", ""), "start": at(b["start"]), "end": at(b["end"]),
            "extendedProperties": {"private": {"health_date": str(day), "health_id": b["id"]}}, "reminders": {"useDefault": True}}


def same(have: dict, want: dict) -> bool:
    t = lambda e, k: str((e.get(k) or {}).get("dateTime", ""))[:16]  # noqa: E731
    return (have.get("summary") == want["summary"] and (have.get("description") or "") == want["description"]
            and t(have, "start") == t(want, "start") and t(have, "end") == t(want, "end"))


def event_time(e: dict, day: dt.date) -> tuple[str, str] | None:
    """(HH:MM, HH:MM) local of a timed event on `day`; None if it is on another day or not timed."""
    from zoneinfo import ZoneInfo
    try:
        s, t = (dt.datetime.fromisoformat((e.get(k) or {})["dateTime"]).astimezone(ZoneInfo(TZ)) for k in ("start", "end"))
    except (KeyError, TypeError, ValueError):
        return None
    return (f"{s:%H:%M}", f"{t:%H:%M}") if s.date() == day else None


def sync_day(cal: str, day: dt.date, blocks: list[dict], seen: dict | None = None, keep: tuple = (), api=call) -> dict:
    """Two-way sync of `day`. `seen` is the last sync's {block id: "HH:MM-HH:MM"}:
    - an event whose time differs from `seen` was moved on the phone: its block takes that time ("moved");
    - an event in `seen` that is gone (or moved to another day) was deleted: its block is "deleted" (skipped);
    - every other block is created or patched to match the plan; an event whose block the plan removed is
      deleted, except ids in `keep` (blocks already dropped: deleted or moved away by hand).
    Returns {"changed", "moved", "deleted", "seen"}."""
    path = f"/calendars/{urllib.parse.quote(cal)}/events"
    lo = dt.datetime.combine(day - dt.timedelta(days=2), dt.time(0)).isoformat() + "Z"
    hi = dt.datetime.combine(day + dt.timedelta(days=3), dt.time(0)).isoformat() + "Z"
    have, page = {}, None
    while True:
        res = api("GET", path, {"privateExtendedProperty": f"health_date={day}", "timeMin": lo, "timeMax": hi, "singleEvents": "true",
                                "maxResults": 100, **({"pageToken": page} if page else {})}) or {}
        for e in res.get("items") or []:
            i = ((e.get("extendedProperties") or {}).get("private") or {}).get("health_id")
            if i in have:  # a duplicate from an interrupted run
                api("DELETE", f"{path}/{e['id']}")
            else:
                have[i] = e
        page = res.get("nextPageToken")
        if not page:
            break
    seen, moved, deleted, out = dict(seen or {}), {}, [], []
    for i, was in seen.items():
        e = have.get(i)
        t = event_time(e, day) if e else None
        if t is None:
            deleted.append(i)
        elif f"{t[0]}-{t[1]}" != was:
            moved[i] = t
    new_seen = {}
    for b in blocks:
        if b["id"] in deleted:
            continue
        if b["id"] in moved:
            b = {**b, "start": moved[b["id"]][0], "end": moved[b["id"]][1]}
        want = event(day, b)
        e = have.pop(b["id"], None)
        if e is None:
            api("POST", path, None, want)
            out.append(f"+{b['id']}")
        elif not same(e, want):
            api("PATCH", f"{path}/{e['id']}", None, want)
            out.append(f"~{b['id']}")
        new_seen[b["id"]] = f"{b['start']}-{b['end']}"
    for i, e in have.items():
        if i not in deleted and i not in keep:
            api("DELETE", f"{path}/{e['id']}")
            out.append(f"-{i}")
    return {"changed": out, "moved": moved, "deleted": deleted, "seen": new_seen}


def upsert_note(cal: str, key: str, day: dt.date, summary: str, description: str, api=call,
                start: str | None = None, end: str | None = None, location: str | None = None) -> str:
    """One event tagged `health_list=<key>` (the grocery list): all-day on `day`, or timed `start`–`end` ("HH:MM",
    e.g. a pickup slot) with a location; not touched by sync_day."""
    path = f"/calendars/{urllib.parse.quote(cal)}/events"
    # the other kind's field is nulled so a PATCH can switch an all-day event to a timed one and back
    when = ({"start": {"dateTime": f"{day}T{start}:00", "timeZone": TZ, "date": None}, "end": {"dateTime": f"{day}T{end}:00", "timeZone": TZ, "date": None}}
            if start and end else {"start": {"date": str(day), "dateTime": None}, "end": {"date": str(day + dt.timedelta(days=1)), "dateTime": None}})
    want = {"summary": summary, "description": description, **when, "location": location or "",
            "extendedProperties": {"private": {"health_list": key}}, "reminders": {"useDefault": True}}
    items = (api("GET", path, {"privateExtendedProperty": f"health_list={key}", "maxResults": 10}) or {}).get("items") or []
    for e in items[1:]:
        api("DELETE", f"{path}/{e['id']}")
    if not items:
        api("POST", path, None, want)
        return "added"
    e = items[0]
    from zoneinfo import ZoneInfo

    def at(x):  # an event's start/end as (date, "HH:MM" or None)
        x = x or {}
        if x.get("dateTime"):
            t = dt.datetime.fromisoformat(x["dateTime"]).astimezone(ZoneInfo(TZ))
            return str(t.date()), f"{t:%H:%M}"
        return x.get("date"), None
    if (e.get("summary") == summary and (e.get("description") or "") == description and (e.get("location") or "") == (location or "")
            and at(e.get("start")) == (str(day), start if end else None) and (not end or at(e.get("end")) == (str(day), end))):
        return "in sync"
    api("PATCH", f"{path}/{e['id']}", None, want)
    return "updated"
