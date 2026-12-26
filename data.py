"""Items, heroes, builds and purchase statistics: the public deadlock-api.com API and its copies on disk."""
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path

from advice import COUNTER

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache.json"
COUNTERS = HERE / "counters.json"
IMAGES = HERE / "images"
API = "https://api.deadlock-api.com/v1/"


def download(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch(path):
    return json.loads(download(API + path))


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        path.replace(path.with_suffix(".bak"))  # keep the damaged file
        return default


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def gun_share(popular, items):
    """A hero's bullet share, estimated from the money spent on weapon or spirit items.

    shortcut: purchases are not actual damage; replace if a damage source becomes available.
    """
    spent = {"weapon": 0, "spirit": 0}
    for phase in (popular or {}).values():
        for row in phase if isinstance(phase, list) else []:
            item = items.get(row["item_id"])
            if item and item["slot"] in spent:
                spent[item["slot"]] += row["pick_pct"] * item["cost"]
    total = sum(spent.values())
    # Nobody deals 0% or 100% of a single type, so clamp.
    return min(0.85, max(0.15, spent["weapon"] / total)) if total else 0.5


def parse_assets(raw_items, raw_heroes):
    upgrades = [i for i in raw_items if i.get("type") == "upgrade"]
    by_class = {i["class_name"]: i["id"] for i in upgrades}
    items = {
        i["id"]: {
            "name": i["name"],
            "cost": i.get("cost") or 0,
            "slot": i.get("item_slot_type"),
            "shop": bool(i.get("shopable")),
            "image": i.get("shop_image"),
            "parts": [by_class[c] for c in i.get("component_items") or [] if c in by_class],
        }
        for i in upgrades
    }
    heroes = {
        h["id"]: {"name": h["name"], "class": h.get("class_name"), "gun": gun_share(h.get("popular_items"), items)}
        for h in raw_heroes
        if h.get("player_selectable") and not h.get("disabled")
    }
    return items, heroes


def load_assets():
    try:
        items, heroes = parse_assets(fetch("assets/items"), fetch("assets/heroes"))
        write_json(CACHE, {"items": items, "heroes": heroes})
        return items, heroes
    except OSError:
        cached = read_json(CACHE, None)
        if not cached:
            raise
        # JSON turns integer keys into text
        return tuple({int(k): v for k, v in cached[n].items()} for n in ("items", "heroes"))


def counter_lifts(rows, items):
    """{item: {hero: lift}}: a lift of 1.3 means "bought 30% more often against this hero".

    shortcut: measures what players buy, not whether it wins games; revisit if a counter looks absurd.
    """
    rows = [r for r in rows if items.get(r["item_id"], {}).get("shop")]
    by_hero, by_item = {}, {}
    for r in rows:
        by_hero[r["bucket"]] = by_hero.get(r["bucket"], 0) + r["matches"]
        by_item[r["item_id"]] = by_item.get(r["item_id"], 0) + r["matches"]
    total, out = sum(by_hero.values()), {}
    for r in rows:
        name = items[r["item_id"]]["name"]
        if name in COUNTER and r["matches"]:
            lift = r["matches"] * total / (by_hero[r["bucket"]] * by_item[r["item_id"]])
            out.setdefault(name, {})[str(r["bucket"])] = round(lift, 3)  # text, as after a JSON round trip
    return out


def load_counters(items):
    """Counters computed over the last 30 days, reused from disk for one day (the API takes about 20 s)."""
    saved = read_json(COUNTERS, {})
    if saved and time.time() - COUNTERS.stat().st_mtime < 86400:
        return saved
    try:
        lifts = counter_lifts(json.loads(download(API + "analytics/item-stats?bucket=enemy_hero", 90)), items)
    except (OSError, HTTPException, ValueError):
        return saved
    if lifts:
        write_json(COUNTERS, lifts)
    return lifts or saved


def load_images(items):
    """Downloads missing images of purchasable items (about 10 MB the first time).

    shortcut: an image changed by Valve is not refreshed; delete the images folder to download everything again.
    """
    IMAGES.mkdir(exist_ok=True)

    def one(item_id):
        path = IMAGES / f"{item_id}.png"
        try:
            data = download(items[item_id]["image"])
            if data.startswith(b"\x89PNG"):
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(path)
        except (OSError, HTTPException):
            pass  # without an image, the overlay shows only the name; retried on next launch
    missing = [i for i, v in items.items() if v["shop"] and v.get("image") and not (IMAGES / f"{i}.png").exists()]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, missing))


def category_name(name):
    if not name.startswith("#"):
        return name.strip() or "Other"
    for key, label in (("Early", "Early"), ("Mid", "Mid"), ("Late", "Late")):
        if key in name:
            return label
    return "Other"


def parse_build(raw):
    b = raw["hero_build"]
    categories, seen = [], set()
    for c in b["details"]["mod_categories"]:
        mods = []
        for m in c.get("mods") or []:
            if m["ability_id"] not in seen:
                seen.add(m["ability_id"])
                mods.append({"id": m["ability_id"], "note": (m.get("annotation") or "").strip()})
        if mods:
            categories.append({"name": category_name(c["name"]), "optional": bool(c.get("optional")), "mods": mods})
    if categories and all(c["optional"] for c in categories):
        for c in categories:
            c["optional"] = False
    return {"id": b["hero_build_id"], "hero": b["hero_id"], "name": b["name"].strip(), "categories": categories}


def load_build(build_id):
    rows = fetch(f"builds?build_id={int(build_id)}&only_latest=true")
    if not rows:
        raise ValueError(f"No public build with ID {build_id}.")
    build = parse_build(rows[0])
    if not build["categories"]:
        raise ValueError("This build contains no items.")
    return build
