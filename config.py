"""Settings: the process environment first, then the env file (`$HEALTH_ENV`, default
`~/.config/health-planner/env`). `.env.example` lists every key with its default.

Stdlib only, so the menu provider and garmin_push.py's caller can use it without PyYAML.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

ENV_FILE = Path(os.path.expanduser(os.environ.get("HEALTH_ENV", "~/.config/health-planner/env")))


def load_env(path: Path = ENV_FILE) -> None:
    """KEY=value lines into os.environ; a variable that is already set wins. Values are taken
    literally (one pair of surrounding quotes is dropped, nothing is expanded or run)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        os.environ.setdefault(k.strip(), v)


def setting(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def path_setting(name: str, default: str) -> Path:
    """A path setting with `~` and $VARS expanded."""
    return Path(os.path.expandvars(os.path.expanduser(setting(name, default))))


def list_setting(name: str, default: str = "") -> list[str]:
    """A comma-separated setting as a list of lower-case entries."""
    return [x.strip().lower() for x in setting(name, default).split(",") if x.strip()]


def zone_name() -> str:
    """The IANA name of the zone the day is planned in: TIMEZONE, else this computer's."""
    if setting("TIMEZONE"):
        return setting("TIMEZONE")
    link = os.path.realpath("/etc/localtime")
    return link.split("/zoneinfo/", 1)[1] if "/zoneinfo/" in link else "UTC"


load_env()
if setting("TIMEZONE"):  # "today", "now" and every local time follow this zone
    os.environ["TZ"] = setting("TIMEZONE")
    time.tzset()
