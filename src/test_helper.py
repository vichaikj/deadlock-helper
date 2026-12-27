"""Tests without network or window: python src/test_helper.py"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest import mock

import advice
import data
import game_builds as g
import helper as h
import live
import purchase_mod as m

ITEMS = {
    1: {"name": "Headshot Booster", "cost": 800, "slot": "weapon", "shop": True, "parts": []},
    2: {"name": "Headhunter", "cost": 3200, "slot": "weapon", "shop": True, "parts": [1]},
    3: {"name": "Bullet Resilience", "cost": 3200, "slot": "vitality", "shop": True, "parts": []},
    4: {"name": "Spirit Resilience", "cost": 3200, "slot": "vitality", "shop": True, "parts": []},
    5: {"name": "Weapon Shielding", "cost": 1600, "slot": "vitality", "shop": True, "parts": []},
}
HEROES = {10: {"name": "Haze", "gun": 0.8}, 11: {"name": "Kelvin", "gun": 0.15}}
BUILD = {"id": 9, "hero": 14, "name": "t", "categories": [
    {"name": "Early", "optional": False, "mods": [{"id": 1, "note": ""}, {"id": 2, "note": ""}]},
    {"name": "Green", "optional": True, "mods": [{"id": 3, "note": ""}, {"id": 4, "note": ""}]},
]}


def player(hid, souls="2.0<span class=\"demote\">k</span>", me=False):
    return {"n": "x", "hid": hid, "hn": None, "s": souls, "me": me}


def line(side, players, clock="6:25", v=2):
    msg = json.dumps({"v": v, "side": side, "clock": clock, "players": players})
    return f"10/28 12:10:02 [PanoramaScript] [DMM-LIVE] {msg}\n"


class LogTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "console.log"
        self.path.write_text(line("friendly", [player(99, me=True)]), encoding="utf-8")
        self.log = live.LiveLog(self.path)

    def add(self, text, now=0):
        with open(self.path, "a", encoding="utf-8", newline="") as f:
            f.write(text)
        self.log.poll(now)

    def test_ignores_what_was_there_before_start(self):
        self.log.poll(0)
        self.assertIsNone(self.log.state(0))

    def heroes(self, now=1, heroes=None):
        s = self.log.state(now, heroes)
        return s["me"]["hero"], [p["hero"] for p in s["allies"]], [p["hero"] for p in s["enemies"]]

    def test_local_player_in_the_enemy_slot(self):
        self.add(line("friendly", [player(10), player(None)]) + line("enemy", [player(14, me=True), player(11)]))
        self.assertEqual(self.heroes(), (14, [11], [10]))
        self.assertEqual(self.log.state(1)["clock"], 385)

    def test_hero_found_by_name_when_the_mod_gives_no_id(self):
        self.add(line("friendly", [{**player(None, me=True), "hn": "Kelvin"}])
                 + line("enemy", [{**player(None), "hn": "Haze"}, {**player(None), "hn": "#"}]))
        self.assertEqual(self.heroes(heroes=HEROES), (11, [], [10]))

    def test_player_details_are_none_when_unknown_and_never_the_name(self):
        full = {**player(10), "n": "Secret", "k": 2, "d": 0, "a": 11, "dead": True}
        self.add(line("friendly", [player(14, me=True, souls=None)]) + line("enemy", [full]))
        state = self.log.state(1)
        self.assertEqual(state["enemies"], [{"hero": 10, "souls": 2000, "kills": 2, "deaths": 0, "assists": 11, "dead": True}])
        self.assertEqual(state["me"], {"hero": 14, "souls": None, "kills": None, "deaths": None, "assists": None, "dead": None})
        self.assertNotIn("Secret", repr(state))

    def test_goes_stale(self):
        self.add(line("friendly", [player(14, me=True)]))
        self.assertIsNotNone(self.log.state(59))
        self.assertIsNone(self.log.state(61))

    def test_line_cut_between_two_reads(self):
        whole = line("friendly", [player(14, me=True)])
        self.add(whole[:60])
        self.assertIsNone(self.log.state(0))
        self.add(whole[60:])
        self.assertEqual(self.log.state(0)["me"]["hero"], 14)

    def test_log_recreated_by_the_game(self):
        self.path.write_text("", encoding="utf-8")
        self.log.poll(0)
        self.add(line("friendly", [player(14, me=True)]))
        self.assertEqual(self.log.state(0)["me"]["hero"], 14)

    def test_bad_lines_are_skipped(self):
        self.add(line("friendly", [player(14, me=True)], v=1) + "x [DMM-LIVE] {oops\n" + "x [DMM-LIVE] []\n")
        self.assertIsNone(self.log.state(0))

    def test_new_match_forgets_old_teams(self):
        self.add(line("friendly", [player(14, me=True)], "30:00") + line("enemy", [player(10)], "30:00"))
        self.add(line("friendly", [player(14, me=True)], "0:05"))
        self.assertEqual(self.log.state(0)["enemies"], [])

    def test_souls(self):
        for text, want in (("741", 741), ("2.0k", 2000), ("12,5k", 12500), ("1,234", 1234), (None, None), ("?", None)):
            self.assertEqual(live.parse_souls(text), want, text)


    def test_items_from_both_panels(self):
        say = lambda panel, slots, names: "x [DLH-ITEMS] " + json.dumps({"v": 2, "panel": panel, "slots": slots, "names": names}) + "\n"
        self.assertIsNone(self.log.bag(0))
        self.add(say("A", 1, ["a", "b"]) + say("B", 2, ["a", "b"]))
        self.assertEqual((self.log.bag(1), self.log.unread), ({"a", "b"}, 1))
        self.add(say("A", 0, []) + say("B", 0, []), 2)
        self.assertEqual((self.log.bag(3), self.log.unread), (set(), 0))
        self.assertIsNone(self.log.bag(63))

    def test_items_left_from_the_previous_match_are_ignored(self):
        say = lambda slots, *names: self.add("x [DLH-ITEMS] " + json.dumps({"v": 2, "panel": "A", "slots": slots, "names": names}) + "\n")
        say(2, "a", "b")
        say(0)
        say(1, "a", "b")
        self.assertEqual((self.log.bag(1), self.log.unread), (None, 1))
        say(2, "a", "b", "c")
        self.assertEqual((self.log.bag(1), self.log.unread), ({"c"}, 1))
        self.log = live.LiveLog(self.path)  # overlay restarted during the match
        self.assertIsNone(self.log.bag(1))
        say(1, "a", "c")  # the shop updated "b"
        say(2, "a", "b", "c")
        self.assertEqual(self.log.bag(1), {"b", "c"})
        self.add(line("friendly", [player(14, me=True)], "30:00") + line("friendly", [player(14, me=True)], "0:05"))
        self.assertIsNone(self.log.bag(1))
        say(3, "a", "b", "c")  # sent before the game emptied the inventory
        self.assertIsNone(self.log.bag(1))

    def test_same_build_bought_again_is_recognized_once_most_slots_are_filled(self):
        """Counts of a real match: 11 items left from the previous one, 2 new ones."""
        old, new = [f"old {n}" for n in range(11)], ["x", "y"]
        say = lambda slots, *names: self.add("x [DLH-ITEMS] " + json.dumps({"v": 2, "panel": "A", "slots": slots, "names": names}) + "\n")
        self.add(line("friendly", [player(14, me=True)], "30:00"))
        say(11, *old)
        self.add(line("friendly", [player(14, me=True)], "0:05"))
        say(11, *old)  # not emptied yet: still the previous match
        self.assertIsNone(self.log.bag(1))
        say(0)
        say(7, *old, *new)
        self.assertEqual((self.log.bag(1), self.log.unread), ({"x", "y"}, 5))
        say(8, *old, *new)
        self.assertEqual((self.log.bag(1), self.log.unread), ({*old, *new}, 5))
        say(7, *old, *new)  # one sold: no going back
        self.assertEqual(self.log.bag(1), {*old, *new})
        say(0)
        say(1, *old, *new)
        self.assertIsNone(self.log.bag(1))

    def test_items_bought_without_opening_the_shop(self):
        say = lambda slots, names, recent: self.add("x [DLH-ITEMS] " + json.dumps(
            {"v": 2, "panel": "A", "slots": slots, "names": names, "recent": recent}) + "\n")
        say(2, [], ["a", "b"])
        self.assertEqual((self.log.bag(1), self.log.unread), ({"a", "b"}, 0))
        say(3, [], ["a", "b"])
        self.assertEqual((self.log.bag(1), self.log.unread), ({"a", "b"}, 1))
        say(1, ["c"], ["a", "b", "c"])  # two were used up by an upgrade
        self.assertEqual((self.log.bag(1), self.log.unread), ({"a", "b", "c"}, 0))
        say(0, ["c"], [])
        say(1, ["c"], ["c"])  # bought again in the next match, while the shop still shows the old one
        self.assertEqual((self.log.bag(1), self.log.unread), ({"c"}, 0))

    def test_unreadable_items_are_not_an_empty_bag(self):
        self.add('[DLH-ITEMS] {"v": 2, "panel": "A", "slots": 1, "names": []}\n'
                 '[DLH-ITEMS] {"v": 2, "panel": "B", "slots": 0, "names": []}\n')
        self.assertIsNone(self.log.bag(1))
        self.assertEqual(self.log.unread, 1)


    def hurt(self, weapon, spirit, total, **more):
        self.add("x [DLH-DAMAGE] " + json.dumps({"v": 1, "dead": False, "weapon": weapon, "spirit": spirit,
                                                 "total": total, **more}) + "\n")
        return self.log.taken()

    def test_damage_adds_up_over_lives(self):
        self.assertEqual(self.log.taken(), (0, 0))
        self.assertEqual(self.hurt(50, 50, 400), (200, 400))
        self.assertEqual(self.hurt(75, 25, 1000), (750, 1000))  # same life
        self.assertEqual(self.hurt(0, 100, 100), (750, 1100))  # next life
        self.log.forget_damage()
        self.assertEqual(self.log.taken(), (0, 0))

    def test_each_death_counts_even_if_the_next_report_is_similar_or_larger(self):
        """Reports of a real match."""
        for weapon, spirit, total in ((57, 42, 4242), (26, 73, 2005), (26, 73, 3091), (32, 67, 5938), (5, 94, 4004)):
            before = self.log.taken()[1]
            self.assertEqual(self.hurt(1, 99, 700, dead=True)[1], before)  # still being filled in
            self.assertEqual(self.hurt(weapon, spirit, total)[1], before + total)
            self.assertEqual(self.hurt(weapon, spirit, total)[1], before + total)  # repeated by the mod
        self.hurt(5, 94, 4004, dead=True)
        self.assertEqual(self.hurt(5, 94, 4004)[1], 19280)  # died, but the report has not changed yet

    def test_restarted_overlay_knows_the_damage_of_this_match_only(self):
        self.add(line("friendly", [player(14, me=True)], "30:00"))
        self.hurt(50, 50, 400)
        self.add(line("friendly", [player(14, me=True)], "0:05"))
        self.log = live.LiveLog(self.path)
        self.assertEqual(self.hurt(50, 50, 400), (0, 0))  # the old report, still shown
        self.hurt(0, 100, 90)
        self.log = live.LiveLog(self.path)
        self.assertEqual(self.hurt(0, 100, 90), (0, 90))

    def test_unusable_damage_is_ignored(self):
        self.hurt(50, 50, 400)
        self.assertEqual(self.hurt(100, 0, 900, dead=True), (200, 400))
        self.assertEqual(self.hurt(None, None, None), (200, 400))
        self.assertEqual(self.hurt(0, 0, 0), (200, 400))
        self.add("[DLH-DAMAGE] {oops\n[DLH-DAMAGE] []\n")
        self.assertEqual(self.log.taken(), (200, 400))

    def test_new_match_forgets_damage(self):
        self.add(line("friendly", [player(14, me=True)], "30:00"))
        self.hurt(50, 50, 400)
        self.add(line("friendly", [player(14, me=True)], "0:05"))
        self.assertEqual(self.log.taken(), (0, 0))
        self.assertEqual(self.hurt(50, 50, 400), (0, 0))  # the old report, still shown
        self.assertEqual(self.hurt(0, 100, 90), (0, 90))
        self.assertEqual(self.hurt(50, 50, 400), (200, 400))


    def test_street_brawl_choices(self):
        card = {"name": "decay", "rare": True, "enhanced": False, "legendary": False, "bonus": 0}
        say = lambda **more: "x [DLH-DRAFT] " + json.dumps({"v": 1, "brawl": True, "options": [], **more}) + "\n"
        self.assertIsNone(self.log.draft(0))
        self.add(say(options=[card]))
        self.assertEqual(self.log.draft(1), [card])
        self.assertIsNone(self.log.draft(61))
        self.add(say() + "[DLH-DRAFT] {oops\n[DLH-DRAFT] []\n", 2)
        self.assertEqual(self.log.draft(2), [])  # chosen
        self.add(say(brawl=False), 3)
        self.assertIsNone(self.log.draft(3))


class RecorderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "matches"
        self.recorder = live.Recorder(self.folder)
        names = iter(f"{n}.jsonl" for n in range(9))
        patch = mock.patch.object(live.time, "strftime", side_effect=lambda _: next(names))
        patch.start()
        self.addCleanup(patch.stop)

    def add(self, clock, now, hero=14, enemies=({"hero": 10},)):
        self.recorder.add({"me": {"hero": hero}, "enemies": list(enemies), "clock": clock}, now)

    def clocks(self):
        return [[json.loads(x)["clock"] for x in p.read_text().splitlines()] for p in sorted(self.folder.glob("*"))]

    def test_one_line_per_30_s_and_one_file_per_match(self):
        for clock, now in ((100, 0), (110, 10), (130, 30), (5, 35)):
            self.add(clock, now)
        self.add(6, 36, hero=10)
        self.assertEqual(self.clocks(), [[100, 130], [5], [6]])

    def test_nothing_is_kept_while_loading(self):
        self.add(None, 0)
        self.add(5, 0, hero=None)
        self.add(5, 0, enemies=())
        self.assertFalse(self.folder.exists())

    def test_unwritable_folder_does_not_stop_the_overlay(self):
        self.folder.write_text("a file in the way")
        self.add(5, 0)
        self.assertEqual(self.folder.read_text(), "a file in the way")


class PurchasesTest(unittest.TestCase):
    items = {i: {"shop": True, "name": f"Item {i}"} for i in (1, 2)}

    def test_only_new_items_are_ticked(self):
        p = live.Purchases()
        self.assertEqual(p.update(None, self.items, 0), (set(), False))
        self.assertEqual(p.update({"item 1", "unknown"}, self.items, 0), ({1}, False))
        self.assertEqual(p.update({"item 1"}, self.items, 1), (set(), False))
        self.assertEqual(p.update({"item 2"}, self.items, 2), ({2}, False))

    def test_empty_bag_means_new_game_only_if_it_lasts(self):
        p = live.Purchases()
        p.update({"item 1"}, self.items, 0)
        self.assertEqual(p.update(set(), self.items, 1), (set(), False))
        self.assertEqual(p.update({"item 1"}, self.items, 2), (set(), False))
        p.update(set(), self.items, 10)
        self.assertEqual(p.update(set(), self.items, 16), (set(), True))
        self.assertEqual(p.update({"item 1"}, self.items, 20), ({1}, False))

    def test_unreadable_bag_keeps_the_game(self):
        p = live.Purchases()
        p.update({"item 1"}, self.items, 0)
        p.update(set(), self.items, 1)
        p.update(None, self.items, 3)
        self.assertEqual(p.update(set(), self.items, 8), (set(), False))


class ModTest(unittest.TestCase):
    def test_archive_and_resource_round_trip(self):
        parts = [(b"RED2", b"abc"), (b"DATA", b"x" * 33)]
        self.assertEqual(m.blocks(m.resource(3, parts)), (3, parts))
        with tempfile.TemporaryDirectory() as d:
            files = {"a/b/one.vjs_c": b"1", "a/b/two.vxml_c": b"22", "c/one.vjs_c": b""}
            m.write_vpk(Path(d) / "t.vpk", files)
            pak = m.Vpk(Path(d) / "t.vpk")
            self.assertEqual({n: pak.read(n) for n in pak.files}, files)

    def test_update_replaces_only_the_installed_copies_of_this_mod(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, LOCALAPPDATA=d):
            game, new = Path(d) / "citadel", Path(d) / "new.vpk"
            addons, stored = game / "addons", Path(d) / "dev.stormix.deadlock-mod-manager/mods/local-1/files"
            for folder in (addons / "profile", stored):
                folder.mkdir(parents=True)
            m.write_vpk(new, {m.SCRIPT: b"new"})
            with mock.patch.object(m, "build", return_value=new) as build:
                m.write_vpk(addons / "pak01_dir.vpk", {"a/other.vjs_c": b"1"})
                (addons / "pak01_000.vpk").write_bytes(b"part")
                others = {p: p.read_bytes() for p in addons.glob("*.vpk")}
                self.assertFalse(m.update(game))
                build.assert_not_called()

                copies = [addons / "pak02_dir.vpk", addons / "local-1_purchase-mod.vpk",
                          addons / "profile/pak01_dir.vpk", stored / "purchase-mod.vpk"]
                for path in copies:
                    m.write_vpk(path, {m.SCRIPT: b"old"})
                with open(copies[0], "rb"), self.assertRaises(PermissionError):  # the game is running
                    m.update(game)
                self.assertEqual(list(addons.glob("*.tmp")), [])
                self.assertTrue(m.update(game))
            self.assertEqual({p.read_bytes() for p in copies}, {new.read_bytes()})
            self.assertEqual({p: p.read_bytes() for p in others}, others)


def pack(raw):
    """LZ4 block with no copies."""
    n, head = len(raw), b""
    if n >= 15:
        head, n = b"\xff" * ((n - 15) // 255) + bytes([(n - 15) % 255]), 15
    return bytes([n << 4]) + head + raw


def build_file(heroes, root=b"LastUsedBuilds"):
    names = b"\0".join([root, *(k.encode() for k in heroes)]) + b"\0"
    first = names + b"\0" * (-len(names) % 4) + struct.pack("<I", len(heroes) + 1)
    values, types = [0], [9, 9]
    for n, build_id in enumerate(heroes.values(), 1):
        values += [n, build_id] if build_id else [n]
        types.append(11 if build_id else 15)
    second = struct.pack("<2I", 1, len(heroes)) + b"\x01\0\0\0" + struct.pack(f"<{len(values)}i", *values) + bytes(types)
    one, two = pack(first), pack(second)
    head = bytearray(g.HEADER)
    head[:4] = b"\x05\x33VK"
    struct.pack_into("<I", head, 20, 1)
    struct.pack_into("<4I", head, 28, len(names), 1, 0, len(types))
    struct.pack_into("<10I", head, 72, len(first), len(one), len(second), len(two), 1, 0, len(values), 0, 0, 2)
    return bytes(head) + one + two


class GameBuildsTest(unittest.TestCase):
    def test_lz4_copy_overlapping_itself(self):
        self.assertEqual(g.lz4(b"\x24ab\x02\0\x10c", 11), b"ababababab" + b"c")

    def test_last_build_of_each_hero(self):
        data = build_file({"hero_astro": 906928, "hero_kali": 0, "hero_haze": 5})
        self.assertEqual(g.last_used(data), {"hero_astro": 906928, "hero_haze": 5})

    def test_unreadable_file_gives_nothing(self):
        good = build_file({"hero_astro": 906928})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "userdata/7/1422450/remote/cfg/cached_hero_builds.kv3"
            path.parent.mkdir(parents=True)
            with mock.patch.object(live, "steam_value", side_effect=lambda key, name: 7 if name == "ActiveUser" else d):
                self.assertEqual(live.last_used_builds(), {})  # missing
                for n in range(len(good)):
                    path.write_bytes(good[:n])
                    self.assertEqual(live.last_used_builds(), {}, n)
                path.write_bytes(build_file({"hero_astro": 1}, b"Other"))
                self.assertEqual(live.last_used_builds(), {})
                path.write_bytes(good)
                self.assertEqual(live.last_used_builds(), {"hero_astro": 906928})


class FollowGameTest(unittest.TestCase):
    def setUp(self):
        self.app = a = h.App.__new__(h.App)  # no window
        a.heroes = {14: {"class": "hero_astro"}, 10: {"class": "hero_haze"}}
        a.builds = {n: {"id": n, "hero": hero} for n, hero in ((1, 14), (2, 14), (3, 10))}
        a.log = live.LiveLog(None)
        a.current, a.owned, a.game_build, a.next_check, a.status = 1, {5}, None, 0, ""
        a.save = a.fill_dialog = lambda: None
        a.run = lambda work: work()()
        self.clock = 0

    def follow(self, build_id, hero=14, answer=None):
        self.clock += 100
        used = {"hero_astro": build_id, "hero_haze": build_id}
        with mock.patch.object(h, "last_used_builds", return_value=used), \
                mock.patch.object(h.time, "monotonic", return_value=self.clock), \
                mock.patch.object(h, "load_build", side_effect=[answer]) as load:
            self.app.follow_game(hero, self.clock)
        return load.call_count

    def test_same_hero_keeps_ticked_items_and_manual_choice(self):
        self.follow(2)
        self.assertEqual((self.app.current, self.app.owned), (2, {5}))
        self.app.current = 1  # chosen by hand
        self.follow(2)
        self.assertEqual(self.app.current, 1)

    def test_choosing_another_build_of_the_hero_keeps_the_match(self):
        self.app.log.life = 500, 1000
        self.app.select(2)
        self.assertEqual((self.app.current, self.app.owned, self.app.log.taken()), (2, {5}, (500, 1000)))
        self.app.select(3)
        self.assertEqual((self.app.current, self.app.owned, self.app.log.taken()), (3, set(), (0, 0)))

    def test_removed_build_gives_way_to_the_same_hero_and_the_last_one_stays(self):
        self.app.current = 2
        for current, left in ((1, [1, 3]), (3, [3]), (3, [3])):
            self.app.remove_build()
            self.assertEqual((self.app.current, list(self.app.builds)), (current, left))

    def test_other_hero_starts_over(self):
        self.follow(3, hero=10)
        self.assertEqual((self.app.current, self.app.owned), (3, set()))

    def test_new_build_is_downloaded(self):
        self.assertEqual(self.follow(9, answer={"id": 9, "hero": 14}), 1)
        self.assertEqual(self.app.current, 9)

    def test_private_or_other_heros_build_is_refused(self):
        for n, answer in ((8, ValueError()), (9, {"id": 9, "hero": 10})):
            self.follow(n, answer=answer)
            self.assertEqual((self.app.current, n in self.app.builds), (1, False))
            self.assertIn("not available online", self.app.status)

    def test_network_failure_is_retried(self):
        self.follow(9, answer=OSError())
        self.assertEqual(self.app.current, 1)
        self.follow(9, answer={"id": 9, "hero": 14})
        self.assertEqual((self.app.current, self.app.status), (9, ""))


class ErrorTest(unittest.TestCase):
    def setUp(self):
        self.app = a = h.App.__new__(h.App)  # no window
        a.root, a.tray, a.jobs = mock.Mock(), mock.Mock(), h.queue.Queue()
        a.builds, a.current, a.enemies, a.owned, a.clock, a.key, a.key_code = {}, None, [], set(), None, "F8", 0x77

    def test_quits_even_if_settings_cannot_be_saved(self):
        with mock.patch.object(h, "write_json", side_effect=PermissionError):
            self.app.quit()
        self.app.root.destroy.assert_called_once_with()

    def test_an_error_does_not_stop_the_loop(self):
        self.app.jobs.put(mock.Mock(side_effect=RuntimeError))
        with self.assertRaises(RuntimeError):
            self.app.tick()
        self.app.root.after.assert_called_once_with(100, self.app.tick)


class LoadingTest(unittest.TestCase):
    """Network failures while loading."""

    def setUp(self):
        self.app = a = h.App.__new__(h.App)  # no window
        a.root, a.run, a.save, a.log = mock.Mock(), mock.Mock(), mock.Mock(), live.LiveLog(None)
        a.builds, a.current, a.matchups, a.asked = {1: {"id": 1}}, 1, {}, {(14, False)}

    def load(self, assets=(ITEMS, HEROES), build=OSError()):
        with mock.patch.object(h, "load_assets", side_effect=[assets]), mock.patch.object(h, "load_build", side_effect=[build]):
            self.app.load_all()()
            if self.app.run.called:
                self.app.load_builds()()

    def test_cut_or_unreadable_answer_uses_the_copy_on_disk(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(data, "CACHE", Path(d) / "c.json"), \
                mock.patch.object(data.urllib.request, "urlopen") as get:
            data.write_json(data.CACHE, {"items": ITEMS, "heroes": HEROES})
            read = get.return_value.__enter__.return_value.read
            for answer in ({"side_effect": IncompleteRead(b"")}, {"side_effect": None, "return_value": b"<html>"}):
                read.configure_mock(**answer)
                self.assertEqual(data.load_assets(), (ITEMS, HEROES))
                self.assertRaises(OSError, data.load_build, 1)

    def test_failed_build_keeps_its_copy_and_the_rest(self):
        self.load()
        self.assertEqual((self.app.items, self.app.builds), (ITEMS, {1: {"id": 1}}))
        self.app.root.after.assert_not_called()

    def test_nothing_to_show_is_retried(self):
        self.load(assets=OSError())
        self.app.builds = {}
        self.load()
        self.assertEqual(self.app.root.after.mock_calls, [mock.call(60000, self.app.run, work)
                                                          for work in (self.app.load_all, self.app.load_builds)])

    def test_build_removed_while_it_was_refreshed_stays_removed(self):
        self.app.builds[2] = {"id": 2}
        with mock.patch.object(h, "load_build", side_effect=lambda i: {"id": i, "new": True}):
            apply = self.app.load_builds()
        del self.app.builds[2]
        apply()
        self.assertEqual(self.app.builds, {1: {"id": 1, "new": True}})

    def test_only_unexpected_errors_are_logged(self):
        self.app.jobs = h.queue.Queue()
        for error, words, logged in ((OSError(), "Network", 0), (ValueError("No build"), "No build", 0), (KeyError(), "errors.log", 1)):
            with mock.patch.object(h.threading, "Thread") as thread, mock.patch.object(h.logging, "exception") as log:
                h.App.run(self.app, mock.Mock(side_effect=error))
                thread.call_args.kwargs["target"]()
            self.app.jobs.get_nowait()()
            self.assertIn(words, self.app.status)
            self.assertEqual((log.call_count, self.app.jobs.empty()), (logged, True))

    def test_missing_statistics_are_asked_again(self):
        for found, times in (({}, 1), ({6: {}}, 1)):
            self.app.items = ITEMS
            with mock.patch.object(h, "load_matchups", return_value=found):
                self.app.load_matchups(14, False)()
            self.assertEqual(self.app.root.after.call_count, times)

    def test_unreadable_game_files_do_not_stop_loading(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "OUT", Path(d)):
            self.assertFalse(m.outdated(d))  # missing
            for content in (b"", b"x" * 40, struct.pack("<3I", 0x55AA1234, 1, 99) + b"txt\0a\0b\0"):
                (Path(d) / "pak01_dir.vpk").write_bytes(content)
                self.assertFalse(m.outdated(d))


class InstanceTest(unittest.TestCase):
    def test_second_launch_is_refused(self):
        name = f"DeadlockHelperTest{os.getpid()}"
        self.assertTrue(h.first_instance(name))
        code = f"import sys, helper; sys.exit(helper.first_instance({name!r}))"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=h.HERE).returncode, 0)


class NewMatchTest(unittest.TestCase):
    def test_button_does_not_tick_the_same_items_again(self):
        a = h.App.__new__(h.App)  # no window
        a.log, a.purchases, a.save = live.LiveLog(None), live.Purchases(), lambda: None
        a.owned = a.purchases.update({"headhunter"}, ITEMS, 0)[0]
        self.assertEqual(a.owned, {2})
        a.clear_match()
        self.assertEqual((a.owned, a.purchases.update({"headhunter"}, ITEMS, 1)[0]), (set(), set()))
        self.assertEqual(a.purchases.update({"headhunter", "weapon shielding"}, ITEMS, 2)[0], {5})


class KeyTest(unittest.TestCase):
    def test_pressed_key_becomes_the_shortcut(self):
        app = h.App.__new__(h.App)  # no window
        app.hotkey, app.save, app.fill_dialog = mock.Mock(), mock.Mock(), mock.Mock()
        app.hotkey.set.return_value = True
        app.key_pressed(mock.Mock(keysym="Shift_L", keycode=0x10))  # still waiting for the real key
        app.hotkey.set.assert_not_called()
        app.key_pressed(mock.Mock(keysym="k", keycode=0x4B))
        self.assertEqual((app.key, app.key_code), ("K", 0x4B))
        app.hotkey.set.assert_called_with(0x4B)
        app.key_pressed(mock.Mock(keysym="Escape", keycode=0x1B))
        self.assertEqual((app.key, app.key_code), ("None", None))


class ClickThroughTest(unittest.TestCase):
    def test_only_the_mouse_style_changes(self):
        app = h.App.__new__(h.App)  # no window
        app.hwnd = 5
        for on, before, after in ((True, 0x08080088, 0x080800A8), (False, 0x080800A8, 0x08080088)):
            with mock.patch.object(h.ctypes, "windll") as windll:
                windll.user32.GetWindowLongW.return_value = before
                app.let_clicks_through(on)
                windll.user32.SetWindowLongW.assert_called_once_with(5, -20, after)


class CursorTest(unittest.TestCase):
    def test_hidden_pointer(self):
        for found, flags, cursor, shown in ((1, 1, 65539, True), (1, 0, 65539, False), (1, 1, None, False), (0, 1, 65539, False)):
            def fill(ref):
                ref._obj.flags, ref._obj.cursor = flags, cursor
                return found
            with mock.patch.object(h.ctypes, "windll") as windll:
                windll.user32.GetCursorInfo.side_effect = fill
                self.assertEqual(h.cursor_shown(), shown)


class TrayTest(unittest.TestCase):
    def test_clicks(self):
        t = h.Tray.__new__(h.Tray)  # no icon
        t.on_flip, t.menu, t.notify, t.user32 = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
        t.restarted, t.data = 0xC123, h.NotifyIcon()
        t.handle(5, t.CLICK, 1, 0x0200)  # the mouse only moves over the icon
        t.on_flip.assert_not_called()
        t.handle(5, t.CLICK, 1, 0x0202)
        t.on_flip.assert_called_once_with()
        t.menu.assert_not_called()
        t.handle(5, t.CLICK, 1, 0x0205)
        t.menu.assert_called_once_with(5)
        t.notify.assert_not_called()
        t.handle(5, t.restarted, 0, 0)  # the icon comes back when the taskbar restarts
        t.notify.assert_called_once_with(0, t.data)


class ImagesTest(unittest.TestCase):
    def test_only_missing_shop_images_are_saved(self):
        raw = [{"id": i, "type": "upgrade", "class_name": str(i), "name": "x", "shopable": i != 5, "shop_image": f"u{i}"}
               for i in range(1, 6)]
        items, _ = data.parse_assets(raw, [])
        items[6] = {"name": "old cache", "shop": True}
        answers = {"u2": b"\x89PNG new", "u3": b"<html>", "u4": OSError()}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(data, "IMAGES", Path(d)), \
                mock.patch.object(data, "download", side_effect=lambda url: self.answer(answers[url])):
            (Path(d) / "1.png").write_bytes(b"old")
            data.load_images(items)
            self.assertEqual({p.name: p.read_bytes() for p in Path(d).iterdir()}, {"1.png": b"old", "2.png": b"\x89PNG new"})

    @staticmethod
    def answer(value):
        if isinstance(value, Exception):
            raise value
        return value


class AdviceTest(unittest.TestCase):
    def test_upgrade_completes_its_component(self):
        self.assertEqual(advice.main_items(BUILD, set(), ITEMS), [1, 2])
        self.assertEqual(advice.main_items(BUILD, {1}, ITEMS), [2])
        self.assertEqual(advice.main_items(BUILD, {2}, ITEMS), [])

    def test_component_is_deducted_from_price(self):
        self.assertEqual(advice.remaining_cost(2, set(), ITEMS), 3200)
        self.assertEqual(advice.remaining_cost(2, {1}, ITEMS), 2400)

    def tips(self, enemies, owned=(), **more):
        """Suggestions once the main build is bought."""
        return [i for i, _ in advice.advise(BUILD, enemies, {2, *owned}, ITEMS, HEROES, **more)[1]]

    def test_richest_enemy_decides_even_without_statistics(self):
        gun, spirit = {"hero": 10, "souls": 20000}, {"hero": 11, "souls": 20000}
        self.assertEqual(set(self.tips([gun, {**spirit, "souls": 5000}])), {3, 5})
        self.assertEqual(self.tips([{**gun, "souls": 5000}, spirit]), [4])

    def test_measured_damage_outweighs_the_estimate_once_there_is_enough(self):
        enemies = [{"hero": 11, "souls": None}]  # mostly spirit
        self.assertEqual(self.tips(enemies, taken=(100, 100)), [4])
        self.assertEqual(set(self.tips(enemies, taken=(20000, 20000))), {3, 5})
        self.assertEqual(self.tips(enemies, taken=(20000, 20000), owned={3}), [5])
        self.assertEqual(self.tips(enemies, taken=(10000, 20000)), [])

    def test_without_a_known_enemy_the_build_is_followed(self):
        self.assertEqual(advice.advise(BUILD, [{"hero": 777, "souls": 1}], set(), ITEMS, HEROES), (None, [(1, "next in your build")]))

    def test_one_unknown_soul_count_keeps_the_others(self):
        self.assertEqual(advice.weigh([{"souls": 30000}, {"souls": 10000}, {"souls": None}]), [1.5, 0.5, 1])
        self.assertEqual(advice.weigh([{"souls": None}, {"souls": 0}]), [1, 1])


class MatchupTest(unittest.TestCase):
    ITEMS = {**ITEMS, 6: {"name": "Knockdown", "cost": 3200, "slot": "spirit", "shop": True, "parts": []},
             7: {"name": "Decay", "cost": 3200, "slot": "spirit", "shop": True, "parts": []},
             8: {"name": "upgrade_snow_day", "cost": 800, "slot": "spirit", "shop": True, "parts": []},
             9: {"name": "Shrink Ray", "cost": 9999, "slot": "spirit", "shop": True, "parts": []}}
    HEROES = {n: {"name": f"H{n}", "gun": 0.3} for n in (20, 21, 22)}  # no damage type stands out

    @staticmethod
    def stats(**items):
        """i6=(buys, {enemy: (lift, win)})"""
        return {int(k[1:]): {"buys": buys, "vs": {e: (10 ** 6, *v) for e, v in vs.items()}} for k, (buys, vs) in items.items()}

    def advise(self, mine, *heroes, owned=(), souls=None, everyone=None):
        enemies = [{"hero": n, "souls": souls[k] if souls else None} for k, n in enumerate(heroes)]
        return advice.advise(BUILD, enemies, {2, *owned}, self.ITEMS, self.HEROES, mine=mine, everyone=everyone)[1]

    def ids(self, *args, **more):
        return [i for i, _ in self.advise(*args, **more)]

    def test_wins_and_purchases_both_count(self):
        mine = self.stats(i1=(10 ** 6, {20: (1, 0)}), i6=(10 ** 6, {20: (2.7, 1)}), i3=(10 ** 6, {20: (1, 4)}), i4=(10 ** 6, {20: (2.7, -1)}))
        self.assertEqual(self.ids(mine, 20), [3, 6])  # often bought but losing: not suggested
        self.assertIn("against H20: airborne enemies", self.advise(mine, 20)[1][1])
        self.assertIn("2.7x as often against H20 (not in build)", self.advise(mine, 20)[1][1])

    def test_item_your_hero_never_buys_is_skipped_unless_in_the_build(self):
        vs = {20: (1.5, 5)}
        self.assertEqual(self.ids(self.stats(i1=(10 ** 6, {}), i7=(3000, vs), i6=(20000, vs), i3=(3000, vs)), 20), [6, 3])

    def test_event_and_street_brawl_items_are_never_suggested(self):
        vs = {20: (3, 9)}
        self.assertEqual(self.ids(self.stats(i6=(10 ** 6, vs), i8=(10 ** 6, vs), i9=(10 ** 6, vs)), 20), [6])

    def test_rich_enemy_matters_more(self):
        mine = self.stats(i6=(10 ** 6, {20: (1, 2)}), i3=(10 ** 6, {21: (1, 2)}))
        self.assertEqual(self.ids(mine, 20, 21, souls=[30000, 10000]), [6])
        self.assertEqual(self.ids(mine, 20, 21, souls=[10000, 30000]), [3])

    def test_owned_item_is_skipped(self):
        self.assertEqual(self.ids(self.stats(i6=(10 ** 6, {20: (1, 5)})), 20, owned=[6]), [])

    def test_few_purchases_lean_on_all_heroes(self):
        mine, everyone = {6: {"buys": 10 ** 6, "vs": {20: (100, 1, 30)}}}, self.stats(i6=(10 ** 6, {20: (1, 0)}))
        self.assertEqual(self.ids(mine, 20, everyone=everyone), [])
        self.assertEqual(self.ids(mine, 20, everyone=self.stats(i6=(10 ** 6, {20: (1, 3)}))), [6])


class DraftTest(unittest.TestCase):
    ITEMS, HEROES = MatchupTest.ITEMS, MatchupTest.HEROES

    def rank(self, *options, vs=None, **wins):
        """wins: i6=1 means 1 point more than the average item; vs: {item: {enemy: (lift, win)}}"""
        mine = {int(k[1:]): {"buys": 10 ** 9, "win": w, "vs": {e: (10 ** 9, *v) for e, v in (vs or {}).get(int(k[1:]), {}).items()}}
                for k, w in wins.items()}
        return advice.rank_draft([{"name": n, **more} for n, more in options], [{"hero": 20, "souls": None}],
                                 self.ITEMS, self.HEROES, mine)

    def test_wins_then_enhanced_then_enemies_decide(self):
        a, b = ("knockdown", {}), ("decay", {})
        self.assertEqual([r[0] for r in self.rank(a, b, i6=1, i7=0)], [6, 7])
        self.assertEqual([r[0] for r in self.rank(a, ("decay", {"enhanced": True}), i6=1, i7=0)], [7, 6])
        ranked = self.rank(a, b, i6=1, i7=0, vs={7: {20: (1, 3)}})
        self.assertEqual([r[0] for r in ranked], [7, 6])
        self.assertIn("good against H20", ranked[0][3])

    def test_legendary_is_ranked_and_unknown_comes_last(self):
        ranked = self.rank(("???", {"rare": True, "bonus": 1}), ("shrink ray", {"legendary": True}), i9=-5)
        self.assertEqual([r[0] for r in ranked], [9, None])
        self.assertEqual(ranked[1][2], None)
        self.assertIn("rare · +1 bonus item · not recognized", ranked[1][3])


class OrderTest(unittest.TestCase):
    """Build items against match items, on one scale."""
    ITEMS, HEROES = MatchupTest.ITEMS, MatchupTest.HEROES

    def first(self, win, owned=(), minute=20, build=BUILD, **more):
        mine = {6: {"buys": 10 ** 6, "minute": minute, "vs": {20: (10 ** 9, 1, win)}}, 1: {"buys": 10 ** 6, "minute": 3, "vs": {}}}
        return [i for i, _ in advice.advise(build, [{"hero": 20, "souls": None}], set(owned), self.ITEMS, self.HEROES,
                                            mine=mine, **more)[1]]

    def test_only_a_clear_reason_goes_before_the_build(self):
        self.assertEqual(self.first(2, now=20), [1, 6])
        self.assertEqual(self.first(3, now=20), [6, 1])
        self.assertEqual(self.first(1, now=20), [1])

    def test_too_early_or_too_late_waits(self):
        self.assertEqual(self.first(3, now=14), [6, 1])
        self.assertEqual(self.first(3, now=5), [1])
        self.assertEqual(self.first(3, now=60), [1])

    def test_without_a_clock_the_build_tells_how_far_you_are(self):
        self.assertEqual(self.first(3), [1])

    def test_first_item_does_not_flicker(self):
        self.assertEqual(self.first(2.4, now=20, shown=6), [6, 1])
        self.assertEqual(self.first(2.6, now=20, shown=1), [1, 6])

    def test_upgrade_waits_for_the_component_the_build_buys_first(self):
        mine = {2: {"buys": 10 ** 6, "vs": {20: (10 ** 9, 1, 9)}}}
        tips = advice.advise(BUILD, [{"hero": 20, "souls": None}], set(), self.ITEMS, self.HEROES, mine=mine)[1]
        self.assertEqual([i for i, _ in tips], [1])

    def test_stage_follows_clock_and_souls(self):
        rich, poor = {"souls": 12000}, {"souls": 8000}
        match = {"me": rich, "allies": [], "enemies": [poor], "clock": 600}
        self.assertEqual(advice.stage(match), 12)
        self.assertEqual(advice.stage({**match, "me": {"souls": None}}), 10)
        self.assertEqual(advice.stage({**match, "me": {"souls": 90000}}), 14)
        self.assertIsNone(advice.stage(None))
        self.assertIsNone(advice.stage({**match, "clock": None}))


class SurviveTest(unittest.TestCase):
    """Damage or defense first."""
    MINE = {1: {"buys": 100, "minute": 3, "vs": {}}, 4: {"buys": 50, "minute": 20, "vs": {}}}
    SPIRIT, MIXED = (1000, 10000), (5000, 10000)

    def ask(self, taken, owned=(), now=20, mine=MINE):
        known = BUILD, [{"hero": 20, "souls": None}], set(owned), ITEMS, MatchupTest.HEROES, taken, mine, None, now
        return advice.advise(*known)[1], advice.survive(*known)

    def test_one_sided_damage_without_defense_goes_before_the_build(self):
        tips, (urgent, _) = self.ask(self.SPIRIT)
        self.assertEqual(([i for i, _ in tips][:2], urgent), ([4, 1], 4))
        self.assertIn("survive first: 90% of the damage you take is spirit", tips[0][1])

    def test_otherwise_the_build_goes_first_and_it_says_why(self):
        for more, words in (({"owned": [4]}, "already have"), ({"now": 5}, "early"), ({"taken": self.MIXED}, "No damage type")):
            tips, (urgent, verdict) = self.ask(**{"taken": self.SPIRIT, **more})
            self.assertEqual((tips[0][0], urgent), (1, None), words)
            self.assertIn(words, verdict)

    def test_missing_statistics_are_not_called_early(self):
        for mine in (None, {1: {"buys": 100, "minute": 3, "vs": {}}}):
            self.assertIn("statistics", self.ask(self.SPIRIT, now=40, mine=mine)[1][1])

    def test_silent_until_enough_damage_is_read(self):
        self.assertEqual(self.ask((0, 2000))[1], (None, ""))

    def test_most_bought_defense_that_is_not_out_of_date(self):
        mine = {3: {"buys": 90, "minute": 5, "vs": {}}, 5: {"buys": 50, "minute": 30, "vs": {}}}
        self.assertEqual(self.ask((9000, 10000), now=18, mine=mine)[1][0], 3)
        self.assertEqual(self.ask((9000, 10000), now=30, mine=mine)[1][0], 5)


class LateGameTest(unittest.TestCase):
    ITEMS = {**MatchupTest.ITEMS, **{i: {"name": f"T4 {i}", "cost": 6400, "slot": "spirit", "shop": True, "parts": []}
                                     for i in (30, 31, 32, 33, 34)}}
    BUILD = {**BUILD, "categories": [
        {"name": "Late", "optional": False, "mods": [{"id": 2, "note": ""}, {"id": 30, "note": ""}]},
        {"name": "Options", "optional": True, "mods": [{"id": n, "note": ""} for n in (3, 31, 32)]}]}

    def t4(self, owned=(), hero=20, stats=True, **wins):
        mine = MatchupTest.stats(**{k: (10 ** 6, {20: (1, win)}) for k, win in wins.items()}) if stats else None
        return advice.advise(self.BUILD, [{"hero": hero, "souls": None}], {2, *owned}, self.ITEMS, MatchupTest.HEROES,
                             mine=mine, now=60, t4=True)[1]

    def test_build_options_are_ranked_and_other_items_must_stand_out(self):
        tips = self.t4(i3=9, i30=9, i31=-1, i32=1, i33=1, i34=3)
        self.assertEqual([i for i, _ in tips], [34, 32, 31])
        self.assertIn("no clear edge", tips[2][1])
        self.assertNotIn("no clear edge", tips[0][1])

    def test_owned_item_leaves_the_list(self):
        self.assertEqual([i for i, _ in self.t4(owned=[32], i31=0, i32=1)], [31])

    def test_nothing_without_enemies_or_statistics(self):
        self.assertEqual((self.t4(hero=777, i31=9), self.t4(stats=False)), ([], []))

    def test_late_by_the_clock_or_by_the_build(self):
        self.assertFalse(advice.is_late(self.BUILD, set(), self.ITEMS, None))
        self.assertFalse(advice.is_late(self.BUILD, set(), self.ITEMS, 29))
        self.assertTrue(advice.is_late(self.BUILD, set(), self.ITEMS, 30))
        self.assertTrue(advice.is_late(self.BUILD, {2}, self.ITEMS, None))  # only the T4 is left
        self.assertTrue(advice.is_late(self.BUILD, {2, 30}, self.ITEMS, None))


class MatchupDataTest(unittest.TestCase):
    ROWS = [{"item_id": i, "bucket": b, "matches": n, "wins": w, "avg_buy_time_s": 60 * b} for i, b, n, w in
            ((6, 20, 30, 24), (1, 20, 70, 35), (6, 21, 10, 5), (1, 21, 90, 45), (999, 21, 5000, 1), (1, 22, 0, 0))]

    def test_lift_and_win(self):
        found = data.matchups(self.ROWS, MatchupTest.ITEMS)
        self.assertEqual(sorted(found), [1, 6])
        self.assertEqual((found[6]["buys"], found[6]["minute"]), (40, 20.2))
        self.assertEqual(found[6]["win"], 72.5 - 54.5)
        self.assertEqual(found[6]["vs"][20], (30, 1.5, 80 - 72.5 - 59 + 54.5))

    def test_kept_one_day_per_hero_and_an_old_copy_survives_a_failure(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(data, "COUNTERS", Path(d) / "c"), \
                mock.patch.object(data, "download", return_value=json.dumps(self.ROWS).encode()) as get:
            found = data.load_matchups(ITEMS | MatchupTest.ITEMS, 14)
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 14), found)
            self.assertEqual(get.call_count, 1)
            self.assertIn("&hero_ids=14", get.call_args[0][0])
            data.load_matchups(MatchupTest.ITEMS)
            self.assertNotIn("hero_ids", get.call_args[0][0])
            os.utime(data.COUNTERS / "14.json", (0, 0))
            get.side_effect = OSError()
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 14), found)
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 15), {})
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 14, True), {})  # not the normal matches' copy
            self.assertIn("game_mode=street_brawl", get.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
