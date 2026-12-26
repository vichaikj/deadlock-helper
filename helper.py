"""Deadlock Helper: follows a build and suggests defensive items in an always-on-top window.

Only reads console.log and the last builds used (both written by the game), and the public deadlock-api.com API.
Keeps item images in the images folder.
Does not read game memory and sends no key presses.
"""
import ctypes
import json
import os
import queue
import re
import struct
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from http.client import HTTPException
from pathlib import Path

import game_builds
import purchase_mod

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / "settings.json"
CACHE = HERE / "cache.json"
COUNTERS = HERE / "counters.json"
IMAGES = HERE / "images"
API = "https://api.deadlock-api.com/v1/"
DEFAULT_BUILD = 658359  # Luentii Gun Holliday
LIVE_TIMEOUT = 60  # the mod repeats its lines at least every 20 s

ANTI = {
    "gun": ["Weapon Shielding", "Bullet Resilience", "Metal Skin", "Plated Armor"],
    "spirit": ["Spirit Shielding", "Spirit Resilience", "Counterspell", "Spellbreaker"],
}
LABEL = {"gun": "bullet", "spirit": "spirit"}
# shortcut: a guess. Damage taken at which the measurement weighs as much as the estimate; tune if advice reacts too slowly.
TRUST_DAMAGE = 2000
# Items that answer a specific threat. The heroes concerned come from real purchases (counter_lifts).
COUNTER = {
    "Dispel Magic": "damage over time and debuffs",
    "Knockdown": "airborne enemies and ultimates to interrupt",
    "Counterspell": "big abilities to parry",
    "Slowing Hex": "very mobile enemies",
    "Decay": "healing",
}


# ---------- Data ----------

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


# ---------- Advice ----------

def covered(owned, items):
    """Owned items, plus the components already absorbed by their upgrades."""
    out, todo = set(), list(owned)
    while todo:
        i = todo.pop()
        if i not in out:
            out.add(i)
            todo += items.get(i, {}).get("parts", [])
    return out


def remaining_cost(item_id, owned, items):
    def credit(i):
        return items[i]["cost"] if i in owned else sum(credit(p) for p in items[i]["parts"] if p in items)
    return items[item_id]["cost"] - sum(credit(p) for p in items[item_id]["parts"] if p in items)


def next_item(build, owned, items):
    done = covered(owned, items)
    for c in build["categories"]:
        if not c["optional"]:
            for m in c["mods"]:
                if m["id"] in items and m["id"] not in done:
                    return m, c["name"]
    return None


def counter_tips(known, weights, done, by_name, heroes, lifts):
    """The two best counters against this team: [(item_id, reason)], empty if nothing stands out."""
    mean, found = sum(weights) / len(weights), []
    for name, threat in COUNTER.items():
        if name not in by_name or by_name[name] in done:
            continue
        # Below 1.07 it is noise. Capped so one hero cannot hide a threat shared by three.
        hits = [(w / mean * min(lift - 1, 0.3), heroes[e["hero"]]["name"]) for w, e in zip(weights, known)
                if (lift := lifts.get(name, {}).get(str(e["hero"]), 1)) >= 1.07]
        score = sum(s for s, _ in hits)
        if score >= 0.25:  # below the cap, otherwise the tip flickers when the hero drops below average
            who = ", ".join(n for _, n in sorted(hits, reverse=True))
            found.append((score, by_name[name], f"against {who}: {threat}" + (" · buy early" if len(hits) >= 3 else "")))
    return [f[1:] for f in sorted(found, reverse=True)[:2]]


def advise(build, enemies, owned, items, heroes, taken=(0, 0), lifts=None):
    """Returns (enemies' bullet share, [(item_id, reason)]). enemies: [{"hero", "souls"}]; taken: LiveLog.taken()."""
    known = [e for e in enemies if e["hero"] in heroes]
    if not known:
        return None, []
    use_souls = all(e.get("souls") for e in known)
    weights = [e["souls"] if use_souls else 1 for e in known]
    gun = sum(w * heroes[e["hero"]]["gun"] for w, e in zip(weights, known)) / sum(weights)
    bullets, total = taken
    share = (gun * TRUST_DAMAGE + bullets) / (TRUST_DAMAGE + total)
    shares = {"gun": share, "spirit": 1 - share}

    done = covered(owned, items)
    in_build = {m["id"] for c in build["categories"] for m in c["mods"]}
    by_name = {v["name"]: k for k, v in items.items() if v["shop"]}
    out = []
    for kind in sorted(shares, key=shares.get, reverse=True):
        if shares[kind] < 0.35:
            continue
        ids = [by_name[n] for n in ANTI[kind] if n in by_name and by_name[n] not in done]
        ids.sort(key=lambda i: (i not in in_build, items[i]["cost"]))
        part = lambda e: heroes[e["hero"]]["gun"] if kind == "gun" else 1 - heroes[e["hero"]]["gun"]
        threat = max(zip(weights, known), key=lambda we: we[0] * part(we[1]))[1]
        why = f"against {LABEL[kind]} damage, mostly {heroes[threat['hero']]['name']}"
        if use_souls:
            why += f" ({threat['souls'] / 1000:.1f}k souls)"
        for i in ids[: 1 if out else 2]:
            out.append((i, why + ("" if i in in_build else " (not in build)")))
    tips = [(i, why + ("" if i in in_build else " (not in build)"))
            for i, why in counter_tips(known, weights, done, by_name, heroes, lifts or {})]
    taken = {i for i, _ in tips}
    return gun, (tips + [o for o in out if o[0] not in taken])[:3]


# ---------- Log reading ----------

def parse_souls(text):
    m = re.fullmatch(r"([\d.,]+)\s*(k?)", re.sub(r"<[^>]*>", "", text or "").strip(), re.I)
    if not m:
        return None
    try:
        if m[2]:
            return int(float(m[1].replace(",", ".")) * 1000)
        return int(re.sub(r"[.,]", "", m[1]))
    except ValueError:
        return None


def parse_clock(text):
    if not re.fullmatch(r"\d+(:\d\d){1,2}", text or ""):
        return None
    total = 0
    for part in text.split(":"):
        total = total * 60 + int(part)
    return total


class LiveLog:
    """Follows the [DMM-LIVE] (Deadlock Mod Manager's mod) and [DLH-ITEMS] and [DLH-DAMAGE] (purchase_mod.js) lines in console.log."""

    TAG = "[DMM-LIVE] "
    ITEMS_TAG = "[DLH-ITEMS] "
    DAMAGE_TAG = "[DLH-DAMAGE] "

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.sides, self.clock, self.last_seen, self.partial = {}, None, None, b""
        self.bags, self.unread = {}, 0  # panel -> (time, filled slots, item names)
        self.forget_damage()
        # Start from the end: old matches do not count, and the mod repeats itself anyway.
        self.offset = self._size() or 0

    def _size(self):
        try:
            return self.path.stat().st_size if self.path else None
        except OSError:
            return None

    def poll(self, now=None):
        size = self._size()
        if size is None:
            return
        if size < self.offset:  # the game recreated its log
            self.offset, self.partial = 0, b""
        if size == self.offset:
            return
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return
        self.offset += len(data)
        *lines, self.partial = (self.partial + data).split(b"\n")
        for line in lines:
            self._line(line.decode("utf-8", "replace"), time.monotonic() if now is None else now)

    def _items_line(self, text, now):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if isinstance(msg, dict) and msg.get("v") == 2:
            self.bags[msg.get("panel")] = (now, msg.get("slots") or 0, msg.get("names") or [])

    def bag(self, now=None):
        """Names of owned items, or None if the purchase mod is silent or reads no names."""
        now = time.monotonic() if now is None else now
        fresh = [(slots, names) for seen, slots, names in self.bags.values() if now - seen <= LIVE_TIMEOUT]
        found = {n for _, names in fresh for n in names}
        filled = sum(slots for slots, _ in fresh)
        self.unread = max(0, filled - len(found))
        # Filled but unreadable slots are not an empty inventory.
        return None if not fresh or (filled and not found) else found

    def forget_damage(self):
        self.past, self.life = (0, 0), (0, 0)  # (bullet damage, total damage)

    def _damage_line(self, text):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        # When dead, the report may show the teammate you are watching.
        if not isinstance(msg, dict) or msg.get("v") != 1 or msg.get("dead"):
            return
        weapon, spirit, total = (msg.get(k) or 0 for k in ("weapon", "spirit", "total"))
        if not total or not weapon + spirit:
            return
        if total < self.life[1] / 2:  # the report starts over with each life
            self.past = self.taken()
        self.life = total * weapon / (weapon + spirit), total

    def taken(self):
        """(bullet damage, total damage) you took this match, (0, 0) if nothing was read."""
        return self.past[0] + self.life[0], self.past[1] + self.life[1]

    def _line(self, line, now):
        start = line.find(self.DAMAGE_TAG)
        if start >= 0:
            return self._damage_line(line[start + len(self.DAMAGE_TAG):])
        start = line.find(self.ITEMS_TAG)
        if start >= 0:
            return self._items_line(line[start + len(self.ITEMS_TAG):], now)
        start = line.find(self.TAG)
        if start < 0:
            return
        try:
            msg = json.loads(line[start + len(self.TAG):])
        except ValueError:
            return
        if not isinstance(msg, dict) or msg.get("v") != 2:
            return
        clock = parse_clock(msg.get("clock"))
        if clock is not None:
            if self.clock is not None and clock < self.clock - 30:
                self.sides = {}  # new match
                self.forget_damage()
            self.clock = clock
        self.sides[msg.get("side")] = msg.get("players") or []
        self.last_seen = now

    def state(self, now=None, heroes=None):
        """{"me", "enemies", "clock"} if a match is in progress and your team is identified."""
        now = time.monotonic() if now is None else now
        if self.last_seen is None or now - self.last_seen > LIVE_TIMEOUT:
            return None
        # "friendly" is a fixed slot in the game, not your team: look for the local player.
        mine = next((s for s, ps in self.sides.items() if any(p.get("me") for p in ps)), None)
        if mine is None:
            return None
        # The mod often leaves "hid" empty: the hero is then found by name.
        # shortcut: English names only; query the API in the game's language if it is no longer in English.
        ids = {v["name"].lower(): k for k, v in (heroes or {}).items()}

        def hero(p):
            return p.get("hid") or ids.get((p.get("hn") or "").lower())
        me = next(p for p in self.sides[mine] if p.get("me"))
        enemies = [
            {"hero": hero(p), "souls": parse_souls(p.get("s"))}
            for s, ps in self.sides.items() if s != mine
            for p in ps if hero(p)
        ]
        return {"me": hero(me), "enemies": enemies, "clock": self.clock}


class Purchases:
    """Turns the inventory read on screen into items to tick.

    Only what just appeared is ticked: a sold item stays ticked, otherwise the build
    would suggest it again, and an item unticked by hand stays unticked.
    """

    def __init__(self):
        self.last, self.empty_since, self.unknown = set(), None, 0

    def update(self, bag, items, now):
        """Returns (items to tick, new match?)."""
        if bag is None:
            self.empty_since, self.unknown = None, 0
            return set(), False
        # shortcut: English names only; query the API in the game's language if it is no longer in English.
        held = {i for i, v in items.items() if v["shop"] and v["name"].lower() in bag}
        self.unknown = len(bag) - len(held)
        if bag:
            self.empty_since = None
            new, self.last = held - self.last, held
            return new, False
        if self.last:
            # An inventory empty for more than 5 s is a new match, not just a refresh.
            self.empty_since = now if self.empty_since is None else self.empty_since
            if now - self.empty_since > 5:
                self.last, self.empty_since = set(), None
                return set(), True
        return set(), False


def steam_value(key, name):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam" + key) as k:
        return winreg.QueryValueEx(k, name)[0]


def last_used_builds():
    """{hero class name: build ID} for the signed-in Steam account, empty if it cannot be read."""
    try:
        user = steam_value(r"\ActiveProcess", "ActiveUser")
        path = Path(steam_value("", "SteamPath")) / f"userdata/{user}/1422450/remote/cfg/cached_hero_builds.kv3"
        return game_builds.last_used(path.read_bytes())
    except (OSError, ValueError, IndexError, StopIteration, struct.error):
        return {}


def find_log():
    try:
        steam = Path(steam_value("", "SteamPath"))
        vdf = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for p in re.findall(r'"path"\s+"([^"]+)"', vdf):
        game = Path(p.replace("\\\\", "\\")) / "steamapps/common/Deadlock/game/citadel"
        if game.is_dir():
            return game / "console.log"
    return None


# ---------- Window ----------

BG, CARD, RAISED, FG, DIM, ACCENT = "#15171c", "#20242c", "#363d4a", "#ece7dc", "#969ba6", "#e0a84f"
SLOT = {"weapon": "#e39a4b", "vitality": "#7fc95f", "spirit": "#b78af0"}
# Windows key codes. Without F7 (Deadlock console) or F12 (reserved by Windows).
KEYS = {"None": None, "F6": 0x75, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "Insert": 0x2D, "End": 0x23}


class Hotkey:
    """A global key registered with Windows: other keys are never read."""

    def __init__(self, on_press):
        self.on_press, self.thread = on_press, None

    def set(self, code):
        """Replaces the key. Returns False if another application already uses it."""
        if self.thread:
            ctypes.windll.user32.PostThreadMessageW(self.thread.native_id, 0x0012, 0, 0)  # WM_QUIT
            self.thread.join()
            self.thread = None
        if code is None:
            return True
        ready, result = threading.Event(), []

        def loop():
            user32, msg = ctypes.windll.user32, wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the message queue
            result.append(bool(user32.RegisterHotKey(None, 1, 0x4000, code)))  # MOD_NOREPEAT
            ready.set()
            if result[0]:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == 0x0312:  # WM_HOTKEY
                        self.on_press()
                user32.UnregisterHotKey(None, 1)
        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        ready.wait()
        if result[0]:
            self.thread = thread
        return result[0]


class App:
    def __init__(self, tk, ttk):
        self.tk, self.ttk = tk, ttk
        s = read_json(SETTINGS, {})
        self.builds = {int(k): v for k, v in s.get("builds", {}).items()}
        self.current = s.get("current")
        self.enemies = s.get("enemies", [])
        self.owned = set(s.get("owned", []))
        self.clock = s.get("clock")
        self.key = s.get("key", "F8")
        self.items, self.heroes, self.lifts = {}, {}, {}
        self.icons, self.images_ready = {}, False
        self.show_options = self.folded = False
        self.status, self.drawn, self.dialog = "Loading…", None, None
        self.last_hero = None
        self.game_build, self.next_check = None, 0  # (hero, ID) last seen in the game's file
        self.jobs = queue.Queue()
        self.log = LiveLog(find_log())
        self.purchases, self.bag, self.mod_outdated = Purchases(), None, False

        self.root = root = tk.Tk()
        root.title("Deadlock Helper")
        self.px = root.winfo_fpixels("1i") / 96
        root.overrideredirect(True)
        root.attributes("-topmost", True, "-alpha", 0.97)
        root.configure(bg=BG)
        x, y = s.get("pos", [40, 160])
        x = min(max(0, x), root.winfo_screenwidth() - 100)
        y = min(max(0, y), root.winfo_screenheight() - 60)
        root.geometry(f"+{x}+{y}")
        self.frame = tk.Frame(root, bg=BG, padx=10, pady=8)
        self.frame.pack()
        root.update_idletasks()
        self.no_activate()
        self.visible = True
        self.hotkey = Hotkey(lambda: self.jobs.put(self.flip_visible))
        self.key_error = not self.hotkey.set(KEYS.get(self.key))
        self.run(self.load_all)
        self.tick()

    def no_activate(self):
        """Clicking the overlay does not take the keyboard away from the game."""
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        self.hwnd = hwnd = ctypes.c_void_p(user32.GetParent(self.root.winfo_id()) or self.root.winfo_id())
        style = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)  # NOACTIVATE | TOOLWINDOW

    def flip_visible(self):
        self.visible = not self.visible
        # ShowWindow rather than deiconify: showing again must not take the keyboard away from the game.
        ctypes.windll.user32.ShowWindow(self.hwnd, 4 if self.visible else 0)  # SHOWNOACTIVATE / HIDE

    def set_key(self, name):
        self.key = name
        self.key_error = not self.hotkey.set(KEYS[name])
        self.save()

    # -- network jobs, off the UI thread

    def run(self, work, *args):
        def target():
            try:
                self.jobs.put(work(*args))
            except Exception as e:
                message = str(e) if isinstance(e, ValueError) else f"Network unavailable ({type(e).__name__})."
                self.jobs.put(lambda: self.set_status(message))
        threading.Thread(target=target, daemon=True).start()

    def load_all(self):
        items, heroes = load_assets()
        mod_outdated = bool(self.log.path) and purchase_mod.outdated(self.log.path.parent)
        fresh, failed = {}, 0
        for bid in list(self.builds) or [DEFAULT_BUILD]:
            try:
                fresh[bid] = load_build(bid)
            except (OSError, ValueError):
                failed += 1

        def apply():
            self.items, self.heroes, self.mod_outdated = items, heroes, mod_outdated
            self.builds.update(fresh)
            if self.current not in self.builds:
                self.current = next(iter(self.builds), None)
            self.set_status("Build not refreshed: using the local copy." if failed else "")
            self.save()
            self.run(self.load_icons, items)
            self.run(self.load_lifts, items)
        return apply

    def load_lifts(self, items):
        lifts = load_counters(items)

        def apply():
            self.lifts = lifts
        return apply

    def load_icons(self, items):
        load_images(items)

        def apply():
            self.images_ready = True
        return apply

    def icon(self, item_id, size):
        """Scaled-down item image, or "" if it is missing: Tk then shows only the text."""
        if (item_id, size) not in self.icons:
            try:
                full = self.tk.PhotoImage(master=self.root, file=IMAGES / f"{item_id}.png")
            except self.tk.TclError:
                return ""
            self.icons[item_id, size] = full.subsample(max(1, round(full.width() / (size * self.px))))
        return self.icons[item_id, size]

    def add_build(self, text):
        m = re.fullmatch(r"\s*(\d{1,10})\s*", text)
        if not m:
            return self.set_status("A build ID is a number, for example 658359.")
        self.set_status("Loading build…")

        def work():
            build = load_build(m[1])

            def apply():
                self.builds[build["id"]] = build
                self.select(build["id"])
                self.set_status(f"Added: {build['name']}")
                self.fill_dialog()
            return apply
        self.run(work)

    # -- state

    def set_status(self, text):
        self.status = text

    def save(self):
        write_json(SETTINGS, {
            "builds": self.builds, "current": self.current, "enemies": self.enemies,
            "owned": sorted(self.owned), "clock": self.clock, "key": self.key,
            "pos": [self.root.winfo_x(), self.root.winfo_y()],
        })

    def select(self, build_id):
        self.set_status("")
        if build_id != self.current:
            self.current = build_id
            self.new_game()

    def follow_game(self, hero, now):
        """Uses the build chosen in the game. Acts only when it changes, so a build picked by hand stays."""
        if now < self.next_check or hero not in self.heroes:
            return
        self.next_check = now + 5
        build_id = last_used_builds().get(self.heroes[hero].get("class"))
        if not build_id or (hero, build_id) == self.game_build:
            return
        self.game_build = wanted = hero, build_id
        if build_id in self.builds:
            return self.use_game_build(self.builds[build_id], hero)

        def work():
            build = None
            try:
                build = load_build(build_id)
            except ValueError:
                pass  # not public
            except (OSError, HTTPException):
                def retry():
                    if self.game_build == wanted:
                        self.game_build, self.next_check = None, time.monotonic() + 30
                        self.set_status("Network unavailable: the game's build will be retried.")
                return retry

            def apply():
                if self.game_build == wanted:  # otherwise the game has moved on to another build
                    self.use_game_build(build, hero)
            return apply
        self.run(work)

    def use_game_build(self, build, hero):
        # The game's default builds have IDs that belong to other heroes in the API.
        if not build or build["hero"] != hero:
            return self.set_status("The game's build is not available online: the overlay keeps its own.")
        old = self.builds.get(self.current)
        self.builds[build["id"]] = build
        if old and old["hero"] == hero:
            self.current = build["id"]  # same match: keep the ticked items
            self.save()
        else:
            self.select(build["id"])
        self.set_status("")
        self.fill_dialog()

    def toggle(self, item_id):
        self.owned ^= {item_id}
        self.save()

    def new_game(self):
        self.owned, self.purchases = set(), Purchases()  # what you are carrying will be ticked again
        self.log.forget_damage()
        self.save()

    def make_mod(self):
        if not self.log.path:
            return self.set_status("Deadlock was not found on this PC.")
        self.set_status("Creating the mod…")

        def work():
            out = purchase_mod.build(self.log.path.parent)

            def apply():
                self.mod_outdated = False
                self.set_status(f"{out.name} is ready: add it with 'Add Local Mod' in Deadlock Mod Manager.")
                os.startfile(out.parent)
            return apply
        self.run(work)

    def tick(self):
        while not self.jobs.empty():
            self.jobs.get()()
        self.log.poll()
        live = self.log.state(heroes=self.heroes)
        if live:
            if live["clock"] is not None:
                if self.clock is not None and live["clock"] < self.clock - 30:
                    self.new_game()
                self.clock = live["clock"]
            if live["me"] and live["me"] != self.last_hero:
                self.last_hero = live["me"]
                build = self.builds.get(self.current)
                if build and build["hero"] != live["me"]:
                    match = next((i for i, b in self.builds.items() if b["hero"] == live["me"]), None)
                    if match:
                        self.select(match)
            self.follow_game(live["me"], time.monotonic())
        self.bag = self.log.bag()
        if self.items:
            bought, fresh_game = self.purchases.update(self.bag, self.items, time.monotonic())
            if fresh_game:
                self.new_game()
            elif bought - self.owned:
                self.owned |= bought
                self.save()
        self.draw(live)
        self.root.after(100, self.tick)  # short enough for the key to respond quickly

    # -- drawing

    def draw(self, live):
        enemies = live["enemies"] if live and live["enemies"] else [{"hero": h, "souls": None} for h in self.enemies]
        taken = self.log.taken()
        share = f"{taken[0] / taken[1]:.0%} bullet, {1 - taken[0] / taken[1]:.0%} spirit" if taken[1] else ""
        key = repr((live and live["me"], bool(live), enemies, self.current, sorted(self.owned), share, taken[1] // 500,
                    self.show_options, self.folded, self.status, self.key, self.key_error, len(self.items),
                    self.bag is None, self.log.unread + self.purchases.unknown, self.mod_outdated,
                    self.builds.get(self.current), self.images_ready, bool(self.lifts)))
        if key == self.drawn:
            return
        self.drawn = key
        for w in self.frame.winfo_children():
            w.destroy()
        tk, f = self.tk, self.frame
        wrap = int(300 * self.px)

        def text(parent, value, color=FG, size=9, bold=False, **pack):
            label = tk.Label(parent, text=value, fg=color, bg=parent["bg"], justify="left", anchor="w",
                             wraplength=wrap, font=("Segoe UI", size, "bold" if bold else "normal"))
            label.pack(**{"anchor": "w", "fill": "x", **pack})
            return label

        def button(parent, value, command, side="right"):
            tk.Button(parent, text=value, command=command, bg=RAISED, fg=FG, activebackground=ACCENT, relief="flat",
                      bd=0, padx=7, pady=2, takefocus=0, font=("Segoe UI", 9)).pack(side=side, padx=(4, 0))

        bar = tk.Frame(f, bg=BG, width=wrap)
        bar.pack(fill="x")
        button(bar, "✕", self.quit)
        button(bar, "▾" if self.folded else "▴", self.fold)
        button(bar, "Settings", self.open_dialog)
        title = text(bar, "Deadlock Helper", ACCENT, 10, True, side="left")
        for w in (bar, title):
            w.bind("<ButtonPress-1>", self.grab)
            w.bind("<B1-Motion>", self.drag)
            w.bind("<ButtonRelease-1>", lambda e: self.save())
        tk.Frame(f, bg=BG, width=wrap, height=1).pack()

        if self.key_error:
            text(f, f"The {self.key} key is already taken: choose another one in Settings.", ACCENT)
        if self.mod_outdated:
            text(f, "Deadlock changed its interface: disable the purchase detection mod in Deadlock Mod Manager.", ACCENT)
        if self.status:
            text(f, self.status, DIM)
        build = self.builds.get(self.current)
        if not build or not self.items:
            return

        found = next_item(build, self.owned, self.items)
        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        if found:
            mod, phase = found
            item = self.items[mod["id"]]
            text(card, f"NEXT ITEM · {phase}", DIM, 8)
            text(card, f" {item['name']}", SLOT.get(item["slot"], FG), 13, True).configure(
                image=self.icon(mod["id"], 48), compound="left")
            text(card, f"{remaining_cost(mod['id'], self.owned, self.items)} souls left to pay")
            if mod["note"]:
                text(card, mod["note"][:180], DIM)
            button(card, "Bought", lambda: self.toggle(mod["id"]), side="left")
        else:
            text(card, "Main build complete", ACCENT, 11, True)
        if self.folded:
            return

        gun, tips = advise(build, enemies, self.owned, self.items, self.heroes, taken, self.lifts)
        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        text(card, "SUGGESTED DEFENSE", DIM, 8)
        if gun is None:
            text(card, "Choose the enemies in Settings, or start a match with the Live mod.")
        else:
            ranked = sorted((e for e in enemies if e["hero"] in self.heroes), key=lambda e: -(e["souls"] or 0))
            text(card, " · ".join(self.heroes[e["hero"]]["name"] + (f" {e['souls'] / 1000:.1f}k" if e["souls"] else "")
                                  for e in ranked))
            text(card, f"You took: {share} (measured)" if share else "You took: not read yet, using the estimate", DIM)
            text(card, f"Enemy team: about {gun:.0%} bullet, {1 - gun:.0%} spirit (estimate)", DIM)
            for item_id, why in tips:
                row = tk.Frame(card, bg=CARD)
                row.pack(fill="x", pady=(3, 0))
                button(row, "Bought", lambda i=item_id: self.toggle(i))
                text(row, f" {self.items[item_id]['name']} · {self.items[item_id]['cost']}", SLOT["vitality"], 10, True
                     ).configure(image=self.icon(item_id, 28), compound="left")
                text(card, why, DIM, 8)
            if not tips:
                text(card, "All suggested items are bought.")

        hero = self.heroes.get(build["hero"], {}).get("name", "?")
        text(f, f"{hero} · {build['name']}", ACCENT, 9, True, pady=(6, 0))
        if live and live["me"] and live["me"] != build["hero"]:
            text(f, f"You are playing {self.heroes.get(live['me'], {}).get('name', '?')}: add a build for this hero.", DIM)
        done = covered(self.owned, self.items)
        for c in build["categories"]:
            if c["optional"] and not self.show_options:
                continue
            text(f, c["name"], DIM, 8, pady=(3, 0))
            grid = tk.Frame(f, bg=BG)
            grid.pack(fill="x")
            grid.columnconfigure((0, 1), weight=1, uniform="c")
            for n, m in enumerate(m for m in c["mods"] if m["id"] in self.items):
                item, has = self.items[m["id"]], m["id"] in done
                tk.Button(grid, text=(" ✓ " if has else " ○ ") + item["name"], anchor="w",
                          image=self.icon(m["id"], 22), compound="left", relief="flat", bd=0, bg=BG,
                          fg=DIM if has else SLOT.get(item["slot"], FG), activebackground=CARD, activeforeground=FG,
                          takefocus=0, pady=0, font=("Segoe UI", 9),
                          command=lambda i=m["id"]: self.toggle(i)).grid(row=n // 2, column=n % 2, sticky="ew")
        row = tk.Frame(f, bg=BG)
        row.pack(fill="x", pady=(6, 0))
        button(row, "Hide options" if self.show_options else "Show options", self.flip_options, "left")
        button(row, "New match", self.new_game, "left")
        text(f, "● Match detected" if live else "○ No match detected: manual mode",
             SLOT["vitality"] if live else DIM, 8, pady=(4, 0))
        if self.bag is None:
            text(f, "○ Purchases not detected: tick them by hand", DIM, 8)
        elif missed := self.log.unread + self.purchases.unknown:
            text(f, f"● Purchases detected, except {missed} not recognized: tick by hand", ACCENT, 8)
        else:
            text(f, "● Purchases detected", SLOT["vitality"], 8)
        if KEYS.get(self.key) and not self.key_error:
            text(f, f"{self.key}: show or hide", DIM, 8)

    def flip_options(self):
        self.show_options = not self.show_options

    def fold(self):
        self.folded = not self.folded

    def grab(self, e):
        self.origin = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def drag(self, e):
        self.root.geometry(f"+{e.x_root - self.origin[0]}+{e.y_root - self.origin[1]}")

    def quit(self):
        self.save()
        self.root.destroy()

    # -- settings: a normal window, because the keyboard is needed

    def open_dialog(self):
        if self.dialog and self.dialog.winfo_exists():
            return self.dialog.lift()
        self.dialog = self.tk.Toplevel(self.root, padx=14, pady=12)
        self.dialog.title("Deadlock Helper: settings")
        self.dialog.attributes("-topmost", True)
        self.dialog.resizable(False, False)
        self.fill_dialog()

    def fill_dialog(self):
        d, tk, ttk = self.dialog, self.tk, self.ttk
        if not d or not d.winfo_exists():
            return
        for w in d.winfo_children():
            w.destroy()
        ttk.Label(d, text="Build in use").grid(row=0, column=0, columnspan=2, sticky="w")
        ids = list(self.builds)
        names = [f"{self.heroes.get(self.builds[i]['hero'], {}).get('name', '?')} · {self.builds[i]['name']} ({i})" for i in ids]
        box = ttk.Combobox(d, values=names, state="readonly", width=52)
        if self.current in ids:
            box.current(ids.index(self.current))
        box.bind("<<ComboboxSelected>>", lambda e: self.select(ids[box.current()]))
        box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))

        ttk.Label(d, text="Add a build by its ID (shown in the game)").grid(row=2, column=0, columnspan=2, sticky="w")
        entry = ttk.Entry(d)
        entry.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        entry.bind("<Return>", lambda e: self.add_build(entry.get()))
        ttk.Button(d, text="Add", command=lambda: self.add_build(entry.get())).grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=(2, 8))

        ttk.Label(d, text="Enemies (used if the match is not detected)").grid(row=4, column=0, columnspan=2, sticky="w")
        heroes = sorted(self.heroes, key=lambda h: self.heroes[h]["name"])
        choices = ["None"] + [self.heroes[h]["name"] for h in heroes]
        boxes = []

        def changed(_):
            self.enemies = [heroes[b.current() - 1] for b in boxes if b.current() > 0]
            self.save()
        for n in range(6):
            b = ttk.Combobox(d, values=choices, state="readonly")
            hero = self.enemies[n] if n < len(self.enemies) else None
            b.current(heroes.index(hero) + 1 if hero in heroes else 0)
            b.bind("<<ComboboxSelected>>", changed)
            b.grid(row=5 + n // 2, column=n % 2, sticky="ew", padx=(0 if n % 2 == 0 else 6, 0), pady=2)
            boxes.append(b)

        ttk.Label(d, text="Key to show or hide the overlay").grid(row=8, column=0, sticky="w", pady=(8, 0))
        keys = ttk.Combobox(d, values=list(KEYS), state="readonly")
        keys.set(self.key)
        keys.bind("<<ComboboxSelected>>", lambda e: self.set_key(keys.get()))
        keys.grid(row=8, column=1, sticky="ew", padx=(6, 0), pady=(8, 0))

        ttk.Label(d, text="Purchase detection (mod to add once)").grid(row=9, column=0, sticky="w", pady=(8, 0))
        ttk.Button(d, text="Create the mod", command=self.make_mod).grid(row=9, column=1, sticky="ew", padx=(6, 0), pady=(8, 0))


def main():
    import tkinter as tk
    from tkinter import ttk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text if Windows is scaled
    except OSError:
        pass
    App(tk, ttk).root.mainloop()


if __name__ == "__main__":
    main()
