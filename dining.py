"""An example menu provider: a dining hall whose menus are published by Aurora FoodPro web menus.

    dining.py menu 2026-11-04 [--offline]   # JSON: meal -> kept items (and the excluded ones with a reason)

This is the part of the planner that only fits one kind of place. It was written against one university
dining site; another site that runs the same software (a day page with `?locationNum=…&dtdate=…` and
label pages at `label.aspx?RecNumAndPort=…`) may work by setting MENU_URL and MENU_LOCATION. Anything
else needs its own provider: a module with

    menu(day, offline=False) -> {meal name: [item, ...]}

where an item is {name, rec (any stable id), station, icons: [...], serving, kcal, p, c, f, ingredients,
allergens, label: bool}, and the meal names are Breakfast, Brunch, Lunch or Dinner. Name the module in
MENU_PROVIDER. With no MENU_URL this one returns no menu and the planner uses the fallback meals.

A day's menu page lists every item per meal (Breakfast/Lunch/Dinner tab) and station; each item
links to a label page with serving size, kcal, macros and the ingredients. Menus are cached per
date (refetched after 24 h), labels per recipe (30 days; a recipe's label doesn't change by day).
At most one request per 0.4 s. The HTML is untrusted: see diet.py.

Stdlib only, so it runs under `python3 -I`.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import sys
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import path_setting, setting  # noqa: E402
from diet import compact, safe  # noqa: E402

BASE = setting("MENU_URL").rstrip("/") + "/" if setting("MENU_URL") else ""
LOCATION = setting("MENU_LOCATION")  # the site's number for one dining hall
CACHE = path_setting("HEALTH_CACHE", "~/.cache/health-planner") / "menu"
UA = "Mozilla/5.0 (X11; Linux x86_64) health-planner/1.0 (personal meal planning)"
MENU_TTL, LABEL_TTL, GAP = 24 * 3600, 30 * 86400, 0.4
_last = [0.0]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(url: str) -> str:
    wait = GAP - (time.monotonic() - _last[0])
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    finally:
        _last[0] = time.monotonic()


# ------------------------------------------------------------------ parsing
class _Menu(HTMLParser):
    """Tabs (#pane-N -> meal name), cards (h3.card-title = station), items (a.menu-item-name), icons (img.nutri-icon)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tabs, self.items = {}, []
        self.pane = self.station = None
        self._tab = self._grab = None
        self._buf = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "a" and a.get("role") == "tab" and (a.get("href") or "").startswith("#pane-"):
            self._tab, self._grab, self._buf = a["href"][1:], "tab", ""
        elif tag == "div" and re.fullmatch(r"pane-\d+", a.get("id") or ""):
            self.pane = a["id"]
        elif tag == "h3" and "card-title" in cls:
            self._grab, self._buf = "station", ""
        elif tag == "a" and "menu-item-name" in cls:
            m = re.search(r"RecNumAndPort=([0-9A-Za-z]+\*[0-9]+)", a.get("href") or "")
            if m and self.pane:
                self.items.append({"pane": self.pane, "station": self.station, "rec": m[1], "name": "", "icons": []})
                self._grab, self._buf = "item", ""
        elif tag == "img" and "nutri-icon" in cls and self.items:
            self.items[-1]["icons"].append((a.get("alt") or "").strip())

    def handle_data(self, data):
        if self._grab:
            self._buf += data

    def handle_endtag(self, tag):
        if self._grab == "tab" and tag == "a":
            self.tabs[self._tab] = self._buf.strip()
        elif self._grab == "station" and tag == "h3":
            self.station = safe(self._buf, 40)
        elif self._grab == "item" and tag == "a":
            self.items[-1]["name"] = safe(self._buf)
        else:
            return
        self._grab = None


def parse_menu(page: str) -> dict[str, list[dict]]:
    """meal -> [{station, name, rec, icons}] (icons: the alt texts, e.g. "Contains pork", "vegan")."""
    p = _Menu()
    p.feed(page)
    out: dict[str, list[dict]] = {}
    for it in p.items:
        meal = p.tabs.get(it.pop("pane"))
        if meal:
            out.setdefault(meal, []).append(it)
    return out


def _grams(text: str, label: str) -> float | None:
    m = re.search(label + r"\.?\s*([\d.]+)\s*(m?g)\b", text, re.I)
    if not m:
        return None
    v = float(m[1])
    return v / 1000 if m[2].lower() == "mg" else v


def parse_label(page: str) -> dict:
    """{serving, kcal, p, c, f, fiber, sodium_mg, ingredients, allergens} from a label.aspx page."""
    span = lambda cls: html.unescape(re.sub(r"<[^>]+>", " ", m[1])).strip() if (  # noqa: E731
        m := re.search(rf'class="{cls}"[^>]*>(.*?)</span>', page, re.S)) else ""
    serv = re.findall(r'class="nutfactsservsize"[^>]*>([^<]*)<', page)
    text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style).*?</\1>", "", page, flags=re.S)))
    text = re.sub(r"\s+", " ", text.replace("\xa0", " "))
    kcal = re.search(r"Calories per serving\s*([\d.]+)", text)
    sodium = re.search(r"Sodium\s*([\d.]+)\s*mg", text)
    return {"serving": safe(serv[1] if len(serv) > 1 else "", 30), "kcal": float(kcal[1]) if kcal else None,
            "p": _grams(text, r"Protein"), "c": _grams(text, r"Total Carbohydrate"), "f": _grams(text, r"Total Fat"),
            "fiber": _grams(text, r"Dietary Fiber"), "sodium_mg": float(sodium[1]) if sodium else None,
            "ingredients": span("labelingredientsvalue")[:4000], "allergens": span("labelallergensvalue")[:400]}


# ------------------------------------------------------------------ cache
def _cached(path: Path, ttl: float) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    d["_stale"] = time.time() - d.get("_fetched", 0) > ttl
    return d


def _store(path: Path, d: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**d, "_fetched": time.time()}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def label(rec: str, offline: bool = False) -> dict | None:
    path = CACHE / "labels" / f"{rec.replace('*', '_')}.json"
    c = _cached(path, LABEL_TTL)
    if c and (offline or not c["_stale"]):
        return c
    if offline or not BASE:
        return None
    try:
        d = parse_label(fetch(f"{BASE}label.aspx?RecNumAndPort={rec}"))
    except Exception as e:  # network: keep a stale label rather than none
        log(f"dining: label {rec}: {e}")
        return c
    _store(path, d)
    return d


def menu(day: dt.date, offline: bool = False, labels: bool = True) -> dict[str, list[dict]]:
    """meal -> items with their labels merged in ({} when the hall serves nothing that day or MENU_URL is unset)."""
    path = CACHE / "menus" / f"{day.isoformat()}.json"
    c = _cached(path, MENU_TTL)
    meals = c.get("meals") if c else None
    if not offline and BASE and (meals is None or c["_stale"]):
        try:
            meals = parse_menu(fetch(f"{BASE}?locationNum={LOCATION}&dtdate={day:%m/%d/%Y}"))
            _store(path, {"meals": meals})
        except Exception as e:
            log(f"dining: menu {day}: {e}" + (" (using the cached one)" if meals is not None else ""))
    meals = meals or {}
    if labels:
        for items in meals.values():
            for it in items:
                lab = label(it["rec"], offline)
                it.update({k: v for k, v in (lab or {}).items() if not k.startswith("_")})
                it["label"] = lab is not None
    return meals


def main() -> int:
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == "menu":
        day = dt.date.fromisoformat(a[1])
        print(json.dumps(compact(menu(day, offline="--offline" in a)), indent=1, ensure_ascii=False))
        return 0
    print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
