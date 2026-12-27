"""What the game writes on this PC: the match in console.log and the last builds used."""
import json
import re
import struct
import time
from pathlib import Path

import game_builds

LIVE_TIMEOUT = 60  # the mod repeats its lines at least every 20 s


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
    """Follows the [DMM-LIVE] (Deadlock Mod Manager's mod) and [DLH-ITEMS], [DLH-DAMAGE] and [DLH-DRAFT]
    (purchase_mod.js) lines in console.log."""

    TAG = "[DMM-LIVE] "
    ITEMS_TAG = "[DLH-ITEMS] "
    DAMAGE_TAG = "[DLH-DAMAGE] "
    DRAFT_TAG = "[DLH-DRAFT] "

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.sides, self.clock, self.last_seen, self.partial = {}, None, None, b""
        self.bags, self.unread = {}, 0  # panel -> (time, filled slots, item names, items bought); number of uncertain items
        self.emptied, self.trusted = True, False  # inventory seen empty in this match; leftover items taken as bought again
        self.names, self.leftover = set(), set()  # last item names read; those still shown from the previous match
        self.choices = None  # (time, items to choose from) in Street Brawl
        self.report = None  # last damage report read
        self.forget_damage()
        self.offset = self._size() or 0
        self._replay()

    def _replay(self):
        """Reads what is already in the log, to know which items and damage belong to the previous match."""
        try:
            with open(self.path, "rb") as f:
                for line in f.read(self.offset).split(b"\n"):
                    self._line(line.decode("utf-8", "replace"), float("-inf"))  # too old for bag(), draft() and state()
        except (OSError, TypeError):  # TypeError: no path
            pass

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
            self.names, self.leftover, self.trusted = set(), set(), False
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
            self.bags[msg.get("panel")] = (now, msg.get("slots") or 0, msg.get("names") or [], msg.get("recent") or [])
            filled = sum(slots for _, slots, *_ in self.bags.values())
            if msg.get("slots"):
                self.names = set(msg.get("names") or [])
                self.leftover &= self.names  # the shop has updated the others
                # Trusting them all is wrong for the names beyond the filled slots, ignoring them for the slots without a name.
                if self.leftover and self.emptied and len(self.names) - filled < filled - len(self.names - self.leftover):
                    self.leftover, self.trusted = set(), True
            elif not filled:
                self.leftover, self.emptied, self.trusted = self.names, True, False

    def bag(self, now=None):
        """Names of owned items, or None if the purchase mod is silent or reads no names.

        The shop may show items of the previous match as owned for a long time, so those are left out until enough slots
        are filled for most of them to be bought again.
        Those bought in this match are added, sold ones included: the shop only updates its cards once opened.
        """
        now = time.monotonic() if now is None else now
        fresh = [bag for seen, *bag in self.bags.values() if now - seen <= LIVE_TIMEOUT]
        found = {n for _, names, _ in fresh for n in names} - self.leftover
        filled = sum(slots for slots, *_ in fresh)
        extra = len(found) - filled
        found |= {n for *_, bought in fresh for n in bought}
        self.unread = max(0, filled - len(found)) if extra < 0 else extra if self.trusted else 0
        # Filled but unreadable slots are not an empty inventory.
        return None if not fresh or (filled and not found) else found

    def _draft_line(self, text, now):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if isinstance(msg, dict) and msg.get("v") == 1:
            self.choices = (now, msg.get("options") or []) if msg.get("brawl") else None

    def draft(self, now=None):
        """The items to choose from, [] between two choices, or None outside Street Brawl.

        An item is {"name", "rare", "enhanced", "legendary", "bonus"}, bonus being the number of items given with it.
        """
        now = time.monotonic() if now is None else now
        return self.choices[1] if self.choices and now - self.choices[0] <= LIVE_TIMEOUT else None

    def forget_damage(self):
        self.past, self.life = (0, 0), (0, 0)  # (bullet damage, total damage)
        self.stale = self.report  # last report handled: the game keeps showing it, even in the next match
        self.died = False  # since that report

    def _damage_line(self, text):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict) or msg.get("v") != 1:
            return
        self.died = self.died or bool(msg.get("dead"))
        weapon, spirit, total = (msg.get(k) or 0 for k in ("weapon", "spirit", "total"))
        if not total or not weapon + spirit:
            return
        self.report = weapon, spirit, total
        # When dead, the report may show the teammate you are watching.
        if msg.get("dead") or self.report == self.stale:
            return
        if self.died or total < self.life[1]:  # the report starts over with each life
            self.past = self.taken()
        self.stale, self.died = self.report, False
        self.life = total * weapon / (weapon + spirit), total

    def taken(self):
        """(bullet damage, total damage) you took this match, (0, 0) if nothing was read."""
        return self.past[0] + self.life[0], self.past[1] + self.life[1]

    def _line(self, line, now):
        start = line.find(self.DAMAGE_TAG)
        if start >= 0:
            return self._damage_line(line[start + len(self.DAMAGE_TAG):])
        start = line.find(self.DRAFT_TAG)
        if start >= 0:
            return self._draft_line(line[start + len(self.DRAFT_TAG):], now)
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
                self.bags, self.leftover, self.emptied, self.trusted = {}, self.names, False, False
                self.forget_damage()
            self.clock = clock
        self.sides[msg.get("side")] = msg.get("players") or []
        self.last_seen = now

    def state(self, now=None, heroes=None):
        """{"me", "allies", "enemies", "clock"} if a match is in progress and your team is identified.

        A player is {"hero", "souls", "kills", "deaths", "assists", "dead"}, None where unknown. Names are left out.
        """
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

        def player(p):
            return {"hero": hero(p), "souls": parse_souls(p.get("s")), "kills": p.get("k"),
                    "deaths": p.get("d"), "assists": p.get("a"), "dead": p.get("dead")}
        me = next(p for p in self.sides[mine] if p.get("me"))
        return {
            "me": player(me),
            "allies": [player(p) for p in self.sides[mine] if p is not me and hero(p)],
            "enemies": [player(p) for s, ps in self.sides.items() if s != mine for p in ps if hero(p)],
            "clock": self.clock,
        }


class Recorder:
    """Keeps each match as one JSON line per 30 s, to replay the advice on real matches.

    shortcut: old files are never deleted (about 100 KB per match); clean up if the folder gets large.
    """

    def __init__(self, folder):
        self.folder, self.path, self.last, self.next = Path(folder), None, None, 0

    def add(self, match, now):
        if match["clock"] is None or not match["me"]["hero"] or not match["enemies"]:
            return  # still loading
        if (not self.last or match["clock"] < self.last["clock"] - 30
                or match["me"]["hero"] != self.last["me"]["hero"]):
            self.path, self.next = self.folder / time.strftime("%Y-%m-%d_%H-%M-%S.jsonl"), 0
        if now < self.next:
            return
        self.last, self.next = match, now + 30
        try:
            self.folder.mkdir(exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(match) + "\n")
        except OSError:
            pass  # a full or locked disk must not stop the overlay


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
