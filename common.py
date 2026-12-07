"""Shared helpers: vault paths, note frontmatter, daily notes (stdlib + PyYAML)."""
from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path

import yaml

from config import ENV_FILE, path_setting, setting

FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.S)
VAULT = path_setting("VAULT", "")
DAILY_NOTE_PATTERN = setting("DAILY_NOTE_PATTERN", "%Y-%m-%d.md")


def vault_path(name: str, default: str) -> Path:
    """A setting that is a path inside the vault (an absolute value is used as it is)."""
    return VAULT / os.path.expanduser(setting(name, default))


HEALTH_DIR = vault_path("HEALTH_DIR", "Health")


def rel(path: Path) -> str:
    """A path as it is written in a wikilink or a log line: relative to the vault when it is inside it."""
    try:
        return path.relative_to(VAULT).as_posix()
    except ValueError:
        return str(path)


def require_vault() -> Path:
    if not setting("VAULT") or not VAULT.is_dir():
        raise SystemExit(f"VAULT is not set to an existing folder (in the environment or {ENV_FILE})")
    return VAULT


# ---------------------------------------------------------------- frontmatter
def read_frontmatter(path: Path) -> tuple[dict, str]:
    """Return (frontmatter dict, body). Missing/invalid frontmatter -> ({}, text)."""
    text = path.read_text(encoding="utf-8")
    m = FM_RE.match(text)
    if not m:
        return {}, text
    try:
        data = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return {}, text
    if not isinstance(data, dict):
        return {}, text
    return data, text[m.end():]


def dump_frontmatter(data: dict) -> str:
    # lists and small mappings stay on one line, but the top level is always one key per line
    flow = None if any(isinstance(v, (dict, list)) for v in data.values()) else False
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=flow, width=1000)


def write_frontmatter(path: Path, data: dict, body: str) -> None:
    path.write_text(f"---\n{dump_frontmatter(data)}---\n{body}", encoding="utf-8")


def upsert_frontmatter(path: Path, updates: dict, dry_run: bool = False, delete=()) -> dict:
    """Merge `updates` into the file's frontmatter and drop the keys in `delete`,
    writing only if something changed. Returns the dict of keys that changed (old -> new)."""
    data, body = read_frontmatter(path)
    changed = {}
    for k, v in updates.items():
        if v is None:
            continue
        if data.get(k) != v:
            changed[k] = (data.get(k), v)
            data[k] = v
    for k in delete:
        if k in data and k not in updates:
            changed[k] = (data.pop(k), None)
    if changed and not dry_run:
        write_frontmatter(path, data, body)
    return changed


def as_date(v) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


# ----------------------------------------------------------------- daily notes
def daily_note_path(day: dt.date) -> Path:
    """DAILY_NOTE_PATTERN is a strftime pattern relative to the vault, e.g. `Daily/%Y/%B/%Y-%m-%d.md`."""
    return VAULT / day.strftime(DAILY_NOTE_PATTERN)


def daily_notes(start: dt.date | None = None, end: dt.date | None = None) -> list[tuple[dt.date, Path]]:
    """Every existing daily note (date, path) between `start` and `end`, oldest first."""
    if start and end:
        found = ((d, daily_note_path(d)) for d in (start + dt.timedelta(days=i) for i in range((end - start).days + 1)))
        return [(d, p) for d, p in found if p.exists()]
    out = []
    for p in VAULT.glob(re.sub(r"%[-_0^#]?[A-Za-z]", "*", DAILY_NOTE_PATTERN).replace("%%", "%")):
        try:
            d = dt.datetime.strptime(p.relative_to(VAULT).as_posix(), DAILY_NOTE_PATTERN).date()
        except ValueError:
            continue
        if (start is None or d >= start) and (end is None or d <= end):
            out.append((d, p))
    return sorted(out)


# ----------------------------------------------------------------- Garmin
def bp_keys(data, noon: int = 12) -> dict:
    """Garmin blood-pressure readings (any nesting: the bridge's raw `blood_pressure`, the MCP server's
    get_blood_pressure) → bp_sys_am/bp_dia_am/bp_pulse_am and *_pm, each the mean of the slot's
    readings (morning = before `noon`), for the dates in the data: {date: {key: value}}."""
    found = []

    def walk(x):
        if isinstance(x, dict):
            if x.get("systolic") is not None and x.get("diastolic") is not None:
                found.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(data)
    slots: dict[str, dict[str, list]] = {}
    for r in found:
        ts = str(r.get("measurementTimestampLocal") or r.get("timestampLocal") or "")
        try:
            t = dt.datetime.fromisoformat(ts[:19])
        except ValueError:
            continue
        slot = slots.setdefault(f"{t.date()}|{'am' if t.hour < noon else 'pm'}", {"sys": [], "dia": [], "pulse": []})
        for k, src in (("sys", "systolic"), ("dia", "diastolic"), ("pulse", "pulse")):
            if isinstance(r.get(src), (int, float)):
                slot[k].append(r[src])
    out: dict[str, dict] = {}
    for key, v in slots.items():
        day, part = key.split("|")
        for k, vals in v.items():
            if vals:
                out.setdefault(day, {})[f"bp_{k}_{part}"] = round(sum(vals) / len(vals))
    return out
