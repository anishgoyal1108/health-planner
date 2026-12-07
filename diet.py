"""What is kept from a menu: the dietary filter (DIET_EXCLUDE) and each item's role in a meal.

DIET_EXCLUDE is a comma-separated list. Three entries are built in:
  beef, pork   cuts and products by name ("brisket", "pepperoni"), by the ingredients on the label, and by
               the menu's pork icon. "Turkey bacon" and "veggie burger" pass; an ambiguous name ("burger",
               "sausage", "meatball") is out unless the label's ingredients clear it.
  milk         milk as a drink and milkshakes. Cheese, yogurt, dairy cooked into a dish and oat, soy or
               lactose-free milk pass.
Any other entry is a plain word ("peanut", "shellfish") matched against the item's name, ingredients and
allergens. An empty list keeps everything.

The menu's text is untrusted: it is only parsed into numbers and short names (`safe()`), and the
ingredients are used for the filter, never copied anywhere.

Stdlib only.
"""
from __future__ import annotations

import html
import re

from config import list_setting

SOFT = r"burgers?|sausages?|meatballs?|hot ?dogs?|franks?|steaks?|gyros?|philly|cheesesteak|meatloaf|casings?|gelatin|chili con carne|sloppy joe"
QUAL = r"turkey|chicken|vegan|veggie|vegetable|plant[- ]based|impossible|beyond|black bean|bean|tofu|mushroom|portobello|salmon|tuna|fish|crab|shrimp|cauliflower|udi'?s"
GROUPS = {
    "beef": {"names": "beef|pastrami|brisket|barbacoa|bulgogi|veal|corned", "ingredients": "beef|veal", "phrases": ""},
    "pork": {"names": "pork|ham|hams|bacon|pepperoni|salami|chorizo|prosciutto|pancetta|carnitas|lard|bologna|kielbasa|andouille|capicola|mortadella|soppressata",
             "ingredients": "pork|ham|bacon|lard|gelatin|pepperoni|salami|prosciutto|chorizo|pancetta",
             "phrases": "natural casing|hog casing|collagen casing"},
}
MILK_DRINK = re.compile(r"^((whole|skim|2%|1%|fat[- ]free|non[- ]?fat|low[- ]?fat|reduced[- ]fat|chocolate|strawberry|vanilla|cold|hot|"
                        r"warm|steamed|a|glass|glass of|cups?|\d+)\s+)*milk$|milk ?shakes?", re.I)
ACTIVE: list[str] = []
HARD = ING_BAD = ""
WORDS: list[str] = []


def set_diet(names) -> None:
    """Choose what is excluded (the module starts with DIET_EXCLUDE)."""
    global ACTIVE, HARD, ING_BAD, WORDS
    ACTIVE = [str(n).strip().lower() for n in names if str(n).strip()]
    meat = [GROUPS[n] for n in ACTIVE if n in GROUPS]
    HARD = "|".join(g["names"] for g in meat)
    ING_BAD = "|".join(x for x in ([rf"\b({'|'.join(g['ingredients'] for g in meat)})\b"] if meat else [])
                       + [rf"\b{p}" for g in meat for p in g["phrases"].split("|") if p])
    WORDS = [n for n in ACTIVE if n not in GROUPS and n != "milk"]


def safe(s, limit=50) -> str:
    """A menu name as one inert line (no wikilinks, embeds, code, tables or Templater)."""
    s = re.sub(r"\s+", " ", html.unescape(str(s or ""))).strip()[:limit]
    return re.sub(r"[`<>\[\]#|$%\\*_={}^~]", "", s).strip()


def is_milk(name: str) -> bool:
    """A glass of milk or a milkshake, alone or as part of "x + y"."""
    parts = re.split(r"\s*(?:\+|,|&|\band\b|\bwith\b)\s*", re.sub(r"\([^)]*\)", "", str(name or "")))
    return any(MILK_DRINK.search(p.strip()) for p in parts if p.strip())


def _word(text: str) -> str | None:
    return next((w for w in WORDS if re.search(rf"\b{re.escape(w)}s?\b", text, re.I)), None)


def excluded_name(name: str) -> str | None:
    """For an item without a label (a snack option, a fallback meal): judged by its name alone."""
    if "milk" in ACTIVE and is_milk(name):
        return "milk drink"
    w = _word(str(name or ""))
    if w:
        return f"name: {w}"
    for m in re.finditer(rf"\b({HARD})\b", str(name or ""), re.I) if HARD else ():
        if not re.search(rf"\b({QUAL})\b[\w' -]{{0,20}}$", str(name)[: m.start()], re.I):
            return f"name: {m[1].lower()}"
    return None


def excluded(it: dict) -> str | None:
    """Why a menu item is out, or None. The vegan icon clears a meat name ("Vegan … Beef Stir Fry")."""
    if "milk" in ACTIVE and is_milk(it.get("name")):
        return "milk drink"
    name, ing = str(it.get("name") or ""), str(it.get("ingredients") or "")
    w = _word(f"{name} | {ing} | {it.get('allergens') or ''}")
    if w:
        return f"contains {w}"
    if not HARD:
        return None
    icons = " ".join(it.get("icons") or []).lower()
    if "vegan" in icons.split():
        return None
    if "pork" in ACTIVE and "pork" in icons:
        return "pork icon"
    ing_hit = re.search(ING_BAD, ing, re.I)
    if ing_hit:
        return f"ingredients: {ing_hit[0].lower()}"
    for m in re.finditer(rf"\b({HARD}|{SOFT})\b", name, re.I):
        qualified = re.search(rf"\b({QUAL})\b[\w' -]{{0,20}}$", name[: m.start()], re.I)
        if re.fullmatch(HARD, m[1], re.I) and not qualified:
            return f"name: {m[1].lower()}"
        if not it.get("label") or not ing.strip():
            return f"name: {m[1].lower()} (no ingredients to check)"
    return None


DESSERT = r"cookie|brownie|cake|pie\b|muffin|donut|doughnut|pastry|cupcake|danish|cinnamon roll|scone|pudding|ice cream|sundae|blondie|bar\b|crisp|cobbler|churro|macaron|frosting|syrup"
TOPPING = r"\bgrated|\bbits\b|croutons|\bseeds\b|\bdiced\b|shredded|chopped|crumbles|topping|sprinkles|seasoning"
CONDIMENT = r"dressing|sauce|gravy|salsa|ketchup|mustard|mayo|relish|syrup|butter|jelly|jam|cream cheese|sour cream|dip\b|hummus|guacamole"
VEG = r"broccoli|spinach|green beans?|carrots?|vegetables?|veggies?|salad|kale|zucchini|squash|asparagus|cauliflower|brussels|peas|corn|peppers|greens|cabbage|mushrooms?|fruit|apples?|bananas?|orange|berries|melon|pineapple|grapes|cucumber|tomato|edamame|okra|eggplant|bok choy|slaw|collard"


def role(it: dict) -> str | None:
    """protein / starch / veg / extra, or None (no label, a condiment, topping or dessert: never a pick)."""
    kcal, p, c = it.get("kcal"), it.get("p") or 0, it.get("c") or 0
    name, station = str(it.get("name") or ""), str(it.get("station") or "")
    if not kcal or kcal <= 0:
        return None
    if re.search(DESSERT, name, re.I) or "bakery" in station.lower():
        return None
    if re.search(TOPPING, name, re.I) or re.search(r"\bchips?\b", name, re.I) or (re.search(CONDIMENT, name, re.I) and p < 12):
        return None
    if kcal < 30 and p < 3:
        return None
    if p >= 6 and p * 4 / kcal >= 0.25:
        return "protein"
    if re.search(VEG, name, re.I) and kcal <= 180:
        return "veg"
    if c * 4 / kcal >= 0.5 and kcal >= 80:
        return "starch"
    return "extra" if 60 <= kcal <= 450 else None


def compact(meals: dict[str, list[dict]]) -> dict:
    """The menu as the planner sees it: kept items with numbers only, and what was excluded."""
    out = {}
    for meal, items in meals.items():
        kept, gone = [], []
        for it in items:
            why = excluded(it)
            if why:
                gone.append({"name": it["name"], "why": why})
                continue
            r = role(it)
            if r:
                kept.append({"station": it.get("station"), "name": it["name"], "rec": it["rec"], "role": r,
                             "serving": it.get("serving"), **{k: round(it[k]) for k in ("kcal", "p", "c", "f") if it.get(k) is not None}})
        out[meal] = {"items": kept, "excluded": gone}
    return out


set_diet(list_setting("DIET_EXCLUDE"))
