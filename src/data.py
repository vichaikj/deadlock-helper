"""Items, heroes, builds and purchase statistics: the public deadlock-api.com API and its copies on disk."""
import json
import os
import ssl
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

HERE = Path(__file__).resolve().parent
# Specific to each PC, ignored by Git. The packaged app keeps it elsewhere, as each new version comes in a new folder.
LOCAL = Path(os.environ["LOCALAPPDATA"]) / "DeadlockHelper" if getattr(sys, "frozen", False) else HERE.parent / "local"
LOCAL.mkdir(exist_ok=True)
CACHE = LOCAL / "cache.json"
COUNTERS = LOCAL / "counters"
IMAGES = LOCAL / "images"
API = "https://api.deadlock-api.com/v1/"
LANE_MINUTES = 10  # how long the lane decides what to buy
# Windows may hold a certificate twice, once without its issuer: Python before 3.13 then refuses GitHub at random.
TLS = ssl.create_default_context()
TLS.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN


def download(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=TLS) as r:
            return r.read()
    except HTTPException as e:  # answer cut short: a network failure like any other
        raise OSError(f"Incomplete answer ({type(e).__name__}).") from e


def fetch(path):
    try:
        return json.loads(download(API + path))
    except ValueError as e:
        raise OSError("Unreadable answer.") from e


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


def plain(name):
    """A name as compared: the game and the API do not use the same capitals and spaces."""
    return " ".join((name or "").lower().split())


def by_name(things):
    """{plain name: ID} of heroes or shop items, in English and in the game's language, which wins if they collide."""
    return {plain(v[key]): i for key in ("en", "name") for i, v in things.items() if v.get(key) and v.get("shop", True)}


def parse_assets(raw_items, raw_heroes, names=None):
    """names: {ID: name in the game's language}, to show and to recognize. The advice rules use the English one, "en"."""
    names = names or {}
    upgrades = [i for i in raw_items if i.get("type") == "upgrade"]
    by_class = {i["class_name"]: i["id"] for i in upgrades}
    items = {
        i["id"]: {
            "name": names.get(i["id"]) or i["name"],
            "en": i["name"],
            "cost": i.get("cost") or 0,
            "slot": i.get("item_slot_type"),
            "shop": bool(i.get("shopable")),
            "image": i.get("shop_image"),
            "parts": [by_class[c] for c in i.get("component_items") or [] if c in by_class],
        }
        for i in upgrades
    }
    heroes = {
        h["id"]: {"name": names.get(h["id"]) or h["name"], "en": h["name"], "class": h.get("class_name"), "gun": gun_share(h.get("popular_items"), items)}
        for h in raw_heroes
        if h.get("player_selectable") and not h.get("disabled")
    }
    return items, heroes


def load_names(language):
    """{ID: name} of items and heroes in a Steam language, empty for English or a language the API does not know."""
    if language == "english":
        return {}
    try:
        return {v["id"]: v["name"] for kind in ("items", "heroes") for v in fetch(f"assets/{kind}?language={language}")}
    except HTTPError as e:
        if e.code != 400:
            raise
        return {}


def load_assets(language="english"):
    try:
        items, heroes = parse_assets(fetch("assets/items"), fetch("assets/heroes"), load_names(language))
        write_json(CACHE, {"items": items, "heroes": heroes})
        return items, heroes
    except OSError:
        cached = read_json(CACHE, None)
        if not cached:
            raise
        # JSON turns integer keys into text
        return tuple({int(k): v for k, v in cached[n].items()} for n in ("items", "heroes"))


def matchups(rows, items):
    """{item: {"buys": n, "minute": usual purchase time, "win": points, "vs": {enemy: (buys, lift, win)}}}.

    A lift of 1.3 means "bought 30% more often against this enemy". A win of 2 means the buyer's team wins 2 points
    more often than the item and the enemy explain on their own: a correlation, not a proof. The item's own "win" is
    compared with the average item.
    """
    rows = [r for r in rows if items.get(r["item_id"], {}).get("shop") and r["matches"]]
    by_enemy, by_item, everything, seconds = {}, {}, [0, 0], {}
    for r in rows:
        for total in (by_enemy.setdefault(r["bucket"], [0, 0]), by_item.setdefault(r["item_id"], [0, 0]), everything):
            total[0] += r["matches"]
            total[1] += r["wins"]
        seconds[r["item_id"]] = seconds.get(r["item_id"], 0) + r["matches"] * r["avg_buy_time_s"]

    def rate(total):
        return 100 * total[1] / total[0]
    out = {i: {"buys": total[0], "minute": round(seconds[i] / total[0] / 60, 1),
               "win": round(rate(total) - rate(everything), 3), "vs": {}} for i, total in by_item.items()}
    for r in rows:
        n, item, enemy = r["matches"], by_item[r["item_id"]], by_enemy[r["bucket"]]
        out[r["item_id"]]["vs"][r["bucket"]] = (
            n, round(n * everything[0] / (enemy[0] * item[0]), 3),
            round(rate((n, r["wins"])) - rate(item) - rate(enemy) + rate(everything), 3))
    return out


def daily(path, get):
    """What get() returns, reused from disk for one day. If it fails, an old copy is better than none."""
    saved = read_json(path, {})
    if saved and time.time() - path.stat().st_mtime < 86400:
        return saved
    try:
        found = get()
    except (OSError, ValueError):
        return saved
    if found:
        try:
            COUNTERS.mkdir(exist_ok=True)
            write_json(path, found)
        except OSError:
            pass  # locked or full disk: still usable for this session
    return found or saved


def item_values(rows):
    """{item: points of win probability it adds}, compared with the other items bought in the same situation.

    Unlike plain wins, this is not lowered by items being bought when losing. Only the certain part is kept: the end of
    the interval closest to 0, or 0 when it may be either.
    """
    try:
        return {r["item_id"]: round(max(r["wpa_low"], 0) + min(r["wpa_high"], 0), 3) for r in rows}
    except (KeyError, TypeError) as e:
        raise ValueError("The API changed this experimental statistic.") from e


def load_matchups(items, hero=None, brawl=False):
    """Matchups of a hero's buyers, or of everyone, over the last 30 days of normal or Street Brawl matches.

    A hero's items also get their "wpa", see item_values(), which only exists for normal matches. The API takes about 20 s
    for each, and sometimes gives up.
    """
    name = f"{hero or 'all'}{'-brawl' if brawl else ''}"
    query = (f"&hero_ids={int(hero)}" if hero else "") + ("&game_mode=street_brawl" if brawl else "")

    def rows(path):
        return json.loads(download(API + "analytics/" + path + query, 90))
    with ThreadPoolExecutor(2) as pool:
        values = hero and not brawl and pool.submit(
            daily, COUNTERS / f"{name}-wpa.json", lambda: item_values(rows("item-wpa-stats?bucket=hero")))
        found = daily(COUNTERS / f"{name}.json", lambda: matchups(rows("item-stats?bucket=enemy_hero"), items))
    # JSON turns integer keys into text
    found = {int(i): {**v, "vs": {int(e): tuple(x) for e, x in v["vs"].items()}} for i, v in found.items()}
    for i, value in (values.result() if values else {}).items():
        if int(i) in found:
            found[int(i)]["wpa"] = value
    return found


def lane_stats(rows, items):
    """{item: {"buys", "share": of all purchases, "win": points above the average item, "sell": (share sold, usual minute)}}.

    The API counts an item absorbed by its upgrade as sold, so "sell" is None for an item that has upgrades.
    """
    rows = [r for r in rows if items.get(r["item_id"], {}).get("shop") and r["matches"]]
    upgraded = {p for v in items.values() if v["shop"] for p in v["parts"]}
    buys, wins = sum(r["matches"] for r in rows), sum(r["wins"] for r in rows)
    return {r["item_id"]: {
        "buys": r["matches"], "share": r["matches"] / buys, "win": round(100 * (r["wins"] / r["matches"] - wins / buys), 3),
        "sell": (round(r["sold"] / r["matches"], 3), round(r["avg_sell_time_s"] / 60, 1))
        if r.get("sold") and r["item_id"] not in upgraded else None} for r in rows}


def load_lane(items, hero, enemy=None):
    """lane_stats() of what a hero buys in the first LANE_MINUTES, on any lane or against an enemy on the same lane."""
    query = f"analytics/item-stats?hero_ids={int(hero)}&max_bought_at_s={LANE_MINUTES * 60}"
    if enemy:
        query += f"&enemy_hero_ids={int(enemy)}&same_lane_filter=true"
    found = daily(COUNTERS / f"{hero}-lane{f'-{enemy}' if enemy else ''}.json",
                  lambda: lane_stats(json.loads(download(API + query, 90)), items))
    return {int(i): v for i, v in found.items()}  # JSON turns integer keys into text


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
        except OSError:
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
