"""Tests without network or window: python src/test_helper.py"""
import hashlib
import json
import os
import ssl
import struct
import subprocess
import sys
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

import advice
import data
import game_builds as g
import helper as h
import live
import purchase_mod as m
import threats
import update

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
    return f"10/28 12:10:02 [PanoramaScript] [DLH-TEAMS] {msg}\n"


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

    def test_the_live_mod_of_the_mod_manager_is_ignored(self):
        self.add(line("friendly", [player(14, me=True)]).replace("DLH-TEAMS", "DMM-LIVE"))
        self.assertIsNone(self.log.state(1))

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
        self.assertEqual(state["enemies"], [{"hero": 10, "souls": 2000, "kills": 2, "deaths": 0, "assists": 11, "dead": True,
                                             "lane": False}])
        self.assertEqual(state["me"], {"hero": 14, "souls": None, "kills": None, "deaths": None, "assists": None, "dead": None,
                                       "lane": False})
        self.assertNotIn("Secret", repr(state))

    def test_the_lobby_and_the_end_screen_are_outside_a_match(self):
        outside = []
        for text in ('Map: "start"', "OnGameStateChanged: GameInProgress (7)", "OnGameStateChanged: PostGame (8)", 'Map: "<empty>"',
                     'Map: "dl_hideout"', "OnGameStateChanged: GameInProgress (7)", 'Map: "start"'):
            self.add(f"12/28 22:12:06 {'[Client] ' if 'Map' in text else ''}{text}\n")
            outside.append(self.log.outside)
        self.assertEqual(outside, [False, False, True, True, True, True, False])

    def test_enemies_are_kept_where_they_were_last_seen(self):
        say = lambda *enemies, **more: "x [DLH-FIELD] " + json.dumps({"v": 1, "me": [1, 2], "enemies": enemies, **more}) + "\n"
        spots = lambda now: [(e["dead"], e["at"], e["age"]) for e in self.log.state(now)["field"]["enemies"]]
        self.add(line("friendly", [player(14, me=True)]))
        self.assertIsNone(self.log.state(0)["field"])
        self.log._line(say([10, 20], None), float("-inf"))  # the overlay starts during a match
        self.add(say(None, None), 0)
        self.assertEqual(spots(0), [(False, None, None)] * 2)
        self.add(say([10, 20], None) + "[DLH-FIELD] {oops\n[DLH-FIELD] []\n", 0)
        self.add(say(None, None), 8)
        self.assertEqual(spots(9), [(False, [10, 20], 9), (False, None, None)])
        self.add(say("dead", [5, 5]), 10)
        self.add(say(None, None), 12)
        self.assertEqual(spots(12), [(False, None, None), (False, [5, 5], 2)])  # respawned: not seen since
        self.add(say(None, None, None), 14)  # another list: nobody can be matched
        self.assertEqual(spots(14), [(False, None, None)] * 3)
        self.assertIsNone(self.log.state(25)["field"])

    def test_enemies_on_your_lane(self):
        self.add(line("friendly", [{**player(14, me=True), "lane": 4}])
                 + line("enemy", [{**player(10), "lane": 4}, {**player(11), "lane": 1}, {**player(12), "near": True}, player(13)]))
        self.assertEqual([p["lane"] for p in self.log.state(1)["enemies"]], [True, False, True, False])
        self.add(line("friendly", [player(14, me=True)]))  # your lane unknown: not the same as an unknown one
        self.assertEqual([p["lane"] for p in self.log.state(1)["enemies"]], [False, False, True, False])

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
        self.add(line("friendly", [player(14, me=True)], v=1) + "x [DLH-TEAMS] {oops\n" + "x [DLH-TEAMS] []\n")
        self.assertIsNone(self.log.state(0))

    def test_new_match_forgets_old_teams(self):
        self.add(line("friendly", [player(14, me=True)], "30:00") + line("enemy", [player(10)], "30:00"))
        self.add(line("friendly", [player(14, me=True)], "0:05"))
        self.assertEqual(self.log.state(0)["enemies"], [])

    def test_souls(self):
        for text, want in (("741", 741), ("2.0k", 2000), ("12,5k", 12500), ("1,234", 1234),
                           ("12,5\xa0<span class=\"demote\">k</span>", 12500), ("12.5<span class=\"demote\"> Tsd.</span>", 12500),
                           ("12 <span class=\"demote\">т.</span>", 12000), ("3,1 mil", 3100), (None, None), ("?", None)):
            self.assertEqual(live.parse_souls(text), want, text)


    def test_items_from_both_panels(self):
        say = lambda panel, slots, names: "x [DLH-ITEMS] " + json.dumps({"v": 2, "panel": panel, "slots": slots, "names": names}) + "\n"
        self.assertIsNone(self.log.bag(0))
        self.add(say("A", 1, ["a", "b"]) + say("B", 2, ["a", "b"]))
        self.assertEqual((self.log.bag(1), self.log.unread), ({"a", "b"}, 1))
        self.add(say("A", 0, []) + say("B", 0, []), 2)
        self.assertEqual((self.log.bag(3), self.log.unread), (set(), 0))
        self.assertIsNone(self.log.bag(63))

    def test_a_silent_panel_is_not_a_new_match(self):
        """Dead for 89 s in a real match: only the empty panel had spoken in the last minute."""
        say = lambda panel, slots, names, now: self.add("x [DLH-ITEMS] " + json.dumps({"v": 2, "panel": panel, "slots": slots, "names": names}) + "\n", now)
        say("A", 1, ["a"], 0)
        say("B", 0, [], 10)
        self.assertEqual(self.log.bag(59), {"a"})
        self.assertIsNone(self.log.bag(65))
        say("A", 0, [], 66)  # really empty
        self.assertEqual(self.log.bag(67), set())

    def test_items_left_from_the_previous_match_are_ignored(self):
        say = lambda slots, *names: self.add("x [DLH-ITEMS] " + json.dumps({"v": 2, "panel": "A", "slots": slots, "names": names}) + "\n")
        say(2, "a", "b")
        say(0)
        say(1, "a", "b")
        self.assertEqual((self.log.bag(1), self.log.unread), (None, 1))
        say(2, "a", "b", "c")
        self.assertEqual((self.log.bag(1), self.log.unread), ({"c"}, 1))
        self.assertEqual(self.log.held(), {"c"})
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

    def test_mid_boss_and_rift(self):
        say = lambda **more: "x [DLH-MAP] " + json.dumps({"v": 1, **more}) + "\n"
        field = lambda now: [self.log.state(now)[k] for k in ("boss", "rift")]
        team = line("friendly", [player(14, me=True)])
        self.add(team)
        self.assertEqual(field(0), [False, None])  # an older mod says nothing
        self.add(say(boss=True, rift="soon") + "[DLH-MAP] {oops\n[DLH-MAP] []\n", 1)
        self.assertEqual(field(1), [True, "soon"])
        self.add(team, 62)
        self.assertEqual(field(62), [False, None])  # too old

    def test_minute_of_the_last_rift(self):
        def seen(clock, rift):
            self.add(line("friendly", [player(14, me=True)], clock) + f'[DLH-MAP] {{"v": 1, "rift": {json.dumps(rift)}}}\n')
            return self.log.state(0)["rift_seen"]
        steps = ("10:00", None), ("11:00", "soon"), ("11:30", "open"), ("13:00", None), ("18:00", "soon"), ("0:05", None)
        self.assertEqual([seen(*step) for step in steps], [None, 11, 11, 11, 18, None])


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

    def test_build_puts_the_script_and_layout_in_the_mod(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "layout_ok", return_value=True):
            original = m.resource(3, [(b"RED2", b"abc"), (b"DATA", b"game")])
            m.write_vpk(Path(d) / "pak01_dir.vpk", {m.LAYOUT: original, m.TEMPLATE: original})
            m.build(d, Path(d) / "mod.vpk")
            mod = m.Vpk(Path(d) / "mod.vpk")
            self.assertEqual(m.blocks(mod.read(m.SCRIPT)), (3, [(b"RED2", b"abc"), (b"DATA", m.script())]))
            self.assertIn(m.LAYOUT_XML.encode(), mod.read(m.LAYOUT))

    PLAIN = (b'"GameInfo"\r\n{\r\n\tFileSystem\r\n\t{\r\n\t\t// Search paths are relative\r\n\t\tSearchPaths\r\n\t\t{\r\n'
             b'\t\t\t// (e.g. citadel_vo_*LANGUAGE*)\r\n\t\t\tGame_UILanguage\t\tcitadel_*LANGUAGE*\r\n\r\n'
             b'\t\t\tGame\t\t\t\tcitadel\r\n\t\t\tGame\t\t\t\tcore\r\n\t\t}\r\n\t}\r\n}\r\n\xff')
    MANAGER = (b"// Deadlock Mod Manager - Start\n\t\tSearchPaths\n        {  \n            Game_LowViolence    citadel_lv\n"
               b"            Game                citadel/addons\n            Mod                 citadel\n"
               b"            Write               citadel          \n            Game                citadel\n        }\n")

    def game(self, info):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        game = Path(d.name)
        (game / "gameinfo.gi").write_bytes(info)
        (game / "addons").mkdir()
        (game / "addons/pak01_dir.vpk").write_bytes(b"other mod")
        patch = mock.patch.object(m, "build", side_effect=lambda _, out: m.write_vpk(out, {m.SCRIPT: b"1"}))
        patch.start()
        self.addCleanup(patch.stop)
        return game

    def files(self, game):
        return {p.relative_to(game).as_posix(): p.read_bytes() for p in game.rglob("*") if p.is_file()}

    def test_install_then_remove(self):
        for info in (self.PLAIN, self.MANAGER):
            game = self.game(info)
            before = self.files(game)
            m.install(game)
            installed = self.files(game)
            found = installed["gameinfo.gi"]
            paths = [line.split()[:2] for line in found.splitlines() if line.split()[:1] in ([b"Game"], [b"Mod"], [b"Write"])]
            self.assertEqual(paths[0], [b"Game", b"citadel/deadlock_helper"])
            self.assertEqual([paths.count([key, b"citadel"]) for key in (b"Game", b"Mod", b"Write")], [1, 1, 1])
            self.assertEqual(found.count(b"\r\n"), found.count(b"\n") if info is self.PLAIN else 0)
            m.install(game)
            self.assertEqual(self.files(game), installed)
            m.remove(game)
            self.assertEqual(self.files(game), before)
            self.assertFalse((game / m.FOLDER).exists())
            m.remove(game)  # nothing left to remove
            self.assertEqual(self.files(game), before)

    def test_unknown_gameinfo_is_left_alone(self):
        game = self.game(b"SearchPaths // moved\n")
        before = self.files(game)
        self.assertRaises(ValueError, m.install, game)
        self.assertEqual(self.files(game), before)

    def test_nothing_changes_while_the_game_is_running(self):
        game = self.game(self.PLAIN)
        m.install(game)
        for change, info in ((m.install, self.PLAIN), (m.remove, (game / "gameinfo.gi").read_bytes())):
            (game / "gameinfo.gi").write_bytes(info)
            before = self.files(game)
            with open(m.mod_path(game), "rb"):
                self.assertRaises(PermissionError, change, game)
            self.assertEqual(self.files(game), before)

    def test_status_follows_the_files(self):
        game = self.game(self.PLAIN)
        pak = game / "pak01_dir.vpk"
        pak.write_bytes(b"")
        with mock.patch.object(m, "Vpk"), mock.patch.object(m, "layout_ok", return_value=True) as layout_ok, \
                mock.patch.object(m, "build", side_effect=lambda _, out: out.write_bytes(m.script() + m.LAYOUT_XML.encode())):
            self.assertEqual(m.status(game), m.NOT_INSTALLED)
            m.install(game)
            self.assertEqual(m.status(game), m.INSTALLED)
            (game / "gameinfo.gi").write_bytes(self.PLAIN)  # a game update or a mod manager
            self.assertEqual(m.status(game), m.TURNED_OFF)
            m.install(game)
            self.assertEqual((m.status(game), layout_ok.call_count), (m.INSTALLED, 1))
            with mock.patch.object(m, "script", return_value=b"newer"):
                self.assertEqual(m.status(game), m.OLD)
            layout_ok.return_value = False
            os.utime(pak, (0, 0))
            self.assertEqual(m.status(game), m.OUT_OF_DATE)
            m.remove(game)
            self.assertEqual(m.status(game), m.NOT_INSTALLED)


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
        a.root, a.move, a.tray, a.jobs = mock.Mock(), mock.Mock(), mock.Mock(), h.queue.Queue()
        a.builds, a.current, a.enemies, a.owned, a.clock, a.key, a.key_code = {}, None, [], set(), None, "F8", 0x77
        a.voice, a.opacity, a.at = mock.Mock(), 97, {a.root: (40, 160), a.move: (40, 50)}
        a.size = a.width = 100

    def test_quits_even_if_settings_cannot_be_saved(self):
        with mock.patch.object(h, "write_json", side_effect=PermissionError):
            self.app.quit()
        self.app.root.destroy.assert_called_once_with()

    def test_the_opacity_applies_to_both_windows_and_is_saved(self):
        self.app.set_opacity("49.8")
        for window in (self.app.root, self.app.move):
            window.attributes.assert_called_once_with("-alpha", 0.5)
        with mock.patch.object(h, "write_json") as write:
            self.app.save()
        self.assertEqual(write.call_args.args[1]["opacity"], 50)

    def test_the_size_and_width_apply_to_the_advice_window_and_are_saved(self):
        a = self.app
        a.dpi, a.zoom, a.move_texts, a.move_line, a.place = 1, .5, [mock.Mock() for _ in range(3)], mock.Mock(), mock.Mock()
        a.resize("148.9", "81")
        a.move_line.configure.assert_called_once_with(width=360)  # not the zoom of the other window
        a.move_texts[1].configure.assert_called_once_with(font=("Segoe UI", -26, "bold"), wraplength=360)
        with mock.patch.object(h, "write_json") as write:
            a.save()
        self.assertEqual([write.call_args.args[1][name] for name in ("size", "width")], [150, 80])

    def test_an_error_does_not_stop_the_loop(self):
        self.app.jobs.put(mock.Mock(side_effect=RuntimeError))
        with self.assertRaises(RuntimeError):
            self.app.tick()
        self.app.root.after.assert_called_once_with(100, self.app.tick)


class VoiceTest(unittest.TestCase):
    def setUp(self):
        self.app = a = h.App.__new__(h.App)  # no window
        a.said, a.status = None, ""

    def test_only_new_advice_is_said(self):
        with mock.patch.object(h, "say") as say:
            for move in ("Farm", "Farm", "Play safe", "Farm"):
                self.app.say_new(move)
        self.assertEqual([c.args[0] for c in say.call_args_list], ["Farm", "Play safe", "Farm"])

    def test_your_death_is_not_said_nor_the_same_advice_after_it(self):
        with mock.patch.object(h, "say") as say:
            for move in ("Farm", advice.next_move({"me": {"dead": True}, "clock": 600})[0], "Farm", "Play safe"):
                self.app.say_new(move)
        self.assertEqual([c.args[0] for c in say.call_args_list], ["Farm", "Play safe"])

    def test_a_pc_without_sound_is_not_asked_again_at_each_tick(self):
        with mock.patch.object(h, "say", side_effect=OSError) as say:
            self.app.say_new("Farm")
            self.app.say_new("Farm")
        self.assertEqual(say.call_count, 1)
        self.assertIn("could not be read aloud", self.app.status)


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

    def test_downloads_still_check_certificates(self):
        with mock.patch.object(data.urllib.request, "urlopen") as get:
            data.download("https://x")
        context = get.call_args.kwargs["context"]
        self.assertTrue(context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN)
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))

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

    def test_changing_the_mod_updates_its_status_unless_it_fails(self):
        self.app.log.path, self.app.mod_status = Path("citadel/console.log"), mock.Mock()
        self.app.dialog, self.app.mod_result = mock.Mock(), mock.Mock()
        shown = self.app.mod_result.configure
        with mock.patch.object(m, "status", return_value=m.INSTALLED):
            for error, words in ((PermissionError(), "✗ Close Deadlock"), (OSError("full"), "✗ The mod could not"), (ValueError("no"), "✗ no")):
                self.app.change_mod(mock.Mock(side_effect=error), "Done")
                self.app.run.call_args.args[0]()()
                self.assertIn(words, shown.call_args.kwargs["text"])
            self.app.mod_status.set.assert_not_called()
            self.app.change_mod(mock.Mock(), "Done")
            self.app.run.call_args.args[0]()()
        self.app.mod_status.set.assert_called_once_with(m.INSTALLED)
        self.assertEqual((self.app.status, shown.call_args.kwargs["text"]), ("Done", "✓ Done"))
        shown.reset_mock()
        self.app.dialog.winfo_exists.return_value = False  # Settings closed before the end
        self.app.show_mod_result("Done", True)
        shown.assert_not_called()

    def test_missing_statistics_are_asked_again(self):
        for found, times in (({}, 1), ({6: {}}, 1)):
            self.app.items = ITEMS
            with mock.patch.object(h, "load_matchups", return_value=found):
                self.app.load_matchups(14, False)()
            self.assertEqual(self.app.root.after.call_count, times)

    def test_unreadable_game_files_keep_the_last_status(self):
        with tempfile.TemporaryDirectory() as d:
            m.mod_path(d).parent.mkdir()
            m.mod_path(d).write_bytes(b"")
            self.app.log.path, self.app.mod_status = Path(d) / "console.log", mock.Mock()
            self.assertIsNone(m.status(d))  # missing
            for content in (b"", b"x" * 40, struct.pack("<3I", 0x55AA1234, 1, 99) + b"txt\0a\0b\0"):
                (Path(d) / "pak01_dir.vpk").write_bytes(content)
                self.assertIsNone(m.status(d))
            with mock.patch.object(m, "layout_ok_in", return_value=True):
                self.assertIsNone(m.status(d))  # no gameinfo.gi
            self.app.mod_status_job()()
        self.app.mod_status.set.assert_not_called()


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
        app.hwnds = [5, 6]
        for on, before, after in ((True, 0x08080088, 0x080800A8), (False, 0x080800A8, 0x08080088)):
            with mock.patch.object(h.ctypes, "windll") as windll:
                windll.user32.GetWindowLongW.return_value = before
                app.let_clicks_through(on)
                self.assertEqual(windll.user32.SetWindowLongW.mock_calls, [mock.call(5, -20, after), mock.call(6, -20, after)])


class ScreenTest(unittest.TestCase):
    def test_a_window_stays_inside_its_screen(self):
        area = -1920, 0, 0, 1040  # a second screen on the left
        for wanted, size, found in (((-1800, 160), (340, 800), (-1800, 160)), ((-1800, 700), (340, 800), (-1800, 240)),
                                    ((-100, -20), (340, 800), (-340, 0)), ((-1800, 160), (340, 1200), (-1800, 0))):
            self.assertEqual(h.inside(*wanted, *size, area), found)

    def test_a_window_moves_aside_only_if_it_covers_the_other(self):
        area = 0, 0, 1366, 728
        for spot, main, found in (((40, 50, 320, 80), (40, 160, 340, 500), (40, 50)), ((40, 50, 320, 80), (40, 20, 340, 700), (380, 50)),
                                  ((1000, 50, 320, 80), (1000, 20, 340, 700), (680, 50)),
                                  ((40, 50, 605, 113), (40, 20, 880, 700), (761, 50))):
            self.assertEqual(h.aside(spot, main, area), found)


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


class LanguageTest(unittest.TestCase):
    RAW = ([{"id": 1, "type": "upgrade", "class_name": "a", "name": "Knockdown", "shopable": True}],
           [{"id": 7, "name": "Wraith", "player_selectable": True}])
    FRENCH = [{"id": 1, "name": "Mise\xa0à terre"}], [{"id": 7, "name": "Scopa"}]

    def load(self, *answers):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(data, "CACHE", Path(d) / "c.json"), \
                mock.patch.object(data, "fetch", side_effect=[*self.RAW, *answers]):
            return data.load_assets("french")

    def test_game_names_are_recognized_and_shown_while_rules_use_english(self):
        items, heroes = self.load(*self.FRENCH)
        self.assertEqual((items[1]["name"], heroes[7]["name"], threats.english(items[1])), ("Mise\xa0à terre", "Scopa", "Knockdown"))
        for name in "mise à terre", "MISE\xa0À TERRE", "knockdown":
            self.assertEqual(live.recognized({name, "?"}, items), {1}, name)
        self.assertEqual(data.by_name(heroes), {"wraith": 7, "scopa": 7})

    def test_unknown_language_falls_back_to_english(self):
        items, _ = self.load(HTTPError("u", 400, "Bad Request", {}, None))
        self.assertEqual(items[1]["name"], "Knockdown")

    def test_language_in_use(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(live, "steam_value", return_value="german"):
            log = Path(d) / "common/Deadlock/game/citadel/console.log"
            self.assertEqual((live.game_language(None), live.game_language(log)), ("english", "english"))
            manifest = Path(d) / "appmanifest_1422450.acf"
            manifest.write_text('"UserConfig" { "language" "english" } "MountedConfig" { "language"\t"french" }')
            self.assertEqual(live.game_language(log), "french")
            manifest.write_text("{}")
            self.assertEqual(live.game_language(log), "german")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.source, self.exe = self.dir / "new.exe", self.dir / "app" / "Renamed.exe"
        self.exe.parent.mkdir()
        self.source.write_text("new")
        self.exe.write_text("old")
        (self.exe.parent / "mine.txt").write_text("kept")

    def app(self):
        return self.exe.read_text(), sorted(p.name for p in self.exe.parent.iterdir())

    def test_only_a_newer_release_is_offered(self):
        def answer(tag, name=update.EXE):
            return json.dumps({"tag_name": tag, "assets": [{"name": name, "digest": "d"}]}).encode()
        with mock.patch.object(update, "VERSION", "1.9"):
            for content, want in ((answer("v1.10"), ("1.10", "d")), (answer("v1.9"), None), (answer("v1.8"), None), (answer("beta"), None),
                                  (answer("v2.0", "DeadlockHelper.zip"), None), (b"{}", None), (b"[]", None), (b"<html>", None), (OSError(), None)):
                with mock.patch.object(update, "download", side_effect=[content]):
                    self.assertEqual(update.find(), want, content)

    def test_damaged_download_is_refused(self):
        with mock.patch.object(update, "download", return_value=b"cut"), mock.patch.object(update, "STAGING", self.dir / "staging"):
            with self.assertRaises(ValueError):
                update.prepare("2.0", "sha256:0")
            self.assertFalse(update.STAGING.exists())
            self.assertEqual(update.prepare("2.0", "sha256:" + hashlib.sha256(b"cut").hexdigest()).read_bytes(), b"cut")

    def test_program_is_replaced_and_other_files_stay(self):
        update.swap(self.source, self.exe)
        self.assertEqual(self.app(), ("new", ["Renamed.exe", "mine.txt"]))

    def test_old_version_comes_back_at_any_failure(self):
        before, real = self.app(), update.move
        for fails_at in 1, 2:
            calls = []

            def move(path, to):
                calls.append(path)
                if len(calls) == fails_at:
                    raise PermissionError
                real(path, to)
            with mock.patch.object(update, "move", side_effect=move), self.assertRaises(PermissionError):
                update.swap(self.source, self.exe)
            self.assertEqual(self.app(), before, fails_at)

    def test_failed_download_offers_the_button_again(self):
        a = h.App.__new__(h.App)  # no window
        a.new_version, a.root, a.run = ("2.0", "d"), mock.Mock(), lambda work: work()()
        with mock.patch.object(update, "prepare", side_effect=OSError), mock.patch.object(h.logging, "exception"):
            a.start_update()
        self.assertEqual(a.new_version, ("2.0", "d"))
        a.root.after.assert_not_called()


class SetupTest(unittest.TestCase):
    def test_only_what_is_missing_is_asked(self):
        a = h.App.__new__(h.App)  # no window
        a.log, a.mod_status = live.LiveLog(None), mock.Mock()
        self.assertIn("not found", a.setup()[0])
        with tempfile.TemporaryDirectory() as d:
            a.log = live.LiveLog(Path(d) / "console.log")
            a.mod_status.get.return_value = m.NOT_INSTALLED
            self.assertEqual(len(a.setup()), 2)
            a.log.path.touch()
            self.assertIn("Install the mod", *a.setup())
            a.mod_status.get.return_value = m.INSTALLED
            self.assertEqual(a.setup(), [])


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

    def test_damage_type_is_named_whatever_item_comes_last(self):
        items = {**ITEMS, 99: {"name": "Other", "cost": 800, "slot": "weapon", "shop": True, "parts": []}}
        for hero, words in ((10, "more bullet damage"), (11, "more spirit damage")):
            tips = advice.advise(BUILD, [{"hero": hero, "souls": None}], {2}, items, HEROES)[1]
            self.assertIn(words, tips[0][1])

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
        """wins: i6=1 means 1 point more than the average item on your hero; vs: {item: {enemy: win}}, on all heroes"""
        mine = {int(k[1:]): {"buys": 10 ** 9, "win": w, "vs": {}} for k, w in wins.items()}
        everyone = {i: {"buys": 10 ** 9, "win": 0, "vs": {e: (10 ** 6, 1, win) for e, win in v.items()}} for i, v in (vs or {}).items()}
        return advice.rank_draft([{"name": n, **more} for n, more in options], [{"hero": 20, "souls": None}],
                                 self.ITEMS, self.HEROES, mine, everyone)

    def test_wins_then_enhanced_then_enemies_decide(self):
        a, b = ("knockdown", {}), ("decay", {})
        self.assertEqual([r[0] for r in self.rank(a, b, i6=1, i7=0)], [6, 7])
        self.assertEqual([r[0] for r in self.rank(a, ("decay", {"enhanced": True}), i6=1, i7=0)], [7, 6])
        ranked = self.rank(a, b, i6=1, i7=0, vs={6: {20: -3}, 7: {20: 3}})
        self.assertEqual([r[0] for r in ranked], [7, 6])
        self.assertIn("good against H20", ranked[0][3])
        self.assertIn("weak against H20", ranked[1][3])

    def test_enemies_count_for_a_third(self):
        ranked = self.rank(("knockdown", {}), ("decay", {}), i6=1, i7=0, vs={6: {20: -1}, 7: {20: 1}})
        self.assertEqual([r[0] for r in ranked], [6, 7])

    def test_enemies_are_compared_at_the_same_price(self):
        # Every 3200 item does well against H20: that says nothing about these two.
        ranked = self.rank(("knockdown", {}), ("shrink ray", {}), i6=0, i9=1, vs={6: {20: 9}, 7: {20: 9}, 9: {20: -9}})
        self.assertEqual([(r[0], round(r[2], 2)) for r in ranked], [(9, 1), (6, 0)])

    def test_a_result_on_your_hero_only_against_an_enemy_is_noise(self):
        mine = {6: {"buys": 10 ** 9, "win": 0, "vs": {20: (10 ** 9, 1, 30)}}}
        ranked = advice.rank_draft([{"name": "knockdown"}], [{"hero": 20, "souls": None}], self.ITEMS, self.HEROES, mine)
        self.assertEqual(ranked[0][2], 0)

    def test_close_choices_are_said_to_be(self):
        a, b = ("knockdown", {}), ("decay", {})
        self.assertIn("close call with Decay", self.rank(a, b, i6=0.2, i7=0)[0][3])
        self.assertNotIn("close call", self.rank(a, b, i6=1, i7=0)[0][3])
        self.assertNotIn("close call", self.rank(a, b)[0][3])  # no statistics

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


class MoveTest(unittest.TestCase):
    def move(self, enemies=0, allies=0, me=False, boss=True, rift=None, minute=23, seen=None, field=None, shown=None):
        team = lambda dead, size: [{"dead": n < dead} for n in range(size)]
        return advice.next_move({"me": {"dead": me}, "enemies": team(enemies, 6), "allies": team(allies, 5), "boss": boss, "rift": rift,
                                 "clock": None if minute is None else minute * 60, "rift_seen": seen, "field": field}, shown)[0]

    def test_the_most_urgent_comes_first(self):
        self.assertEqual(self.move(), "Farm")
        self.assertEqual(self.move(enemies=3, rift="open"), "Take the Rejuvenator")
        self.assertEqual(self.move(enemies=3, boss=False), "Take a tower")
        self.assertEqual(self.move(enemies=3, allies=2), "Farm")  # an even fight
        self.assertEqual(self.move(rift="soon"), "Go to the rift")
        self.assertEqual(self.move(rift="open"), "Go to the rift")
        self.assertEqual(self.move(allies=2, rift="open"), "Play safe")
        self.assertEqual(self.move(enemies=6, me=True), "You are dead")

    def test_the_mid_boss_waits_for_the_late_game(self):
        self.assertEqual(self.move(enemies=3, minute=13), "Take a tower")
        self.assertEqual(self.move(enemies=3, minute=20), "Take the Rejuvenator")
        self.assertEqual(self.move(enemies=3, minute=None), "Take a tower")

    def test_the_base_comes_first_when_the_match_can_end(self):
        self.assertEqual(self.move(enemies=5, minute=30), "Attack the base")
        self.assertEqual(self.move(enemies=5, minute=29), "Take the Rejuvenator")
        self.assertEqual(self.move(enemies=4, minute=40), "Take the Rejuvenator")
        self.assertEqual(self.move(enemies=5, allies=4, minute=40), "Farm")

    def test_early_deaths_are_too_short_to_matter(self):
        self.assertEqual(self.move(enemies=3, minute=5), "Farm your lane")
        self.assertEqual(self.move(allies=2, minute=5), "Farm your lane")
        self.assertEqual(self.move(allies=2, minute=8), "Play safe")

    def test_everyone_is_read_as_dead_while_loading(self):
        self.assertEqual(self.move(enemies=5, allies=2, me=True, minute=0), "Farm your lane")

    def test_get_ready_for_the_urn(self):
        moves = {m: self.move(minute=m, seen=0) for m in (4.5, 8.9, 9, 9.9, 10, 13.9, 14, 15, 24.5)}
        self.assertEqual([m for m, move in moves.items() if move == "Get ready for the urn"], [9, 9.9, 14, 24.5])
        self.assertEqual(self.move(minute=14.5, rift="soon"), "Go to the rift")

    def test_get_ready_for_the_rift(self):
        ready = lambda seen, *minutes: [m for m in minutes if self.move(minute=m, seen=seen) == "Get ready for the rift"]
        self.assertEqual(ready(None, 8.5, 10, 11.9, 12, 13), [10, 11.9])  # never seen: no guess after the first one
        self.assertEqual(ready(11, 11.5, 16, 16.4, 16.5, 18.9, 19), [16.5, 18.9])

    def test_unknown_deaths_do_not_count(self):
        self.assertEqual(self.move(), advice.next_move({"me": {"dead": None}, "enemies": [{"dead": None}] * 6, "allies": [], "boss": True,
                                                        "rift": None, "clock": None, "rift_seen": None, "field": None})[0])

    def lane(self, enemies=((20, 30, 2),) * 3 + ((25, 70, 2),), dead=0, me=(60, 60), guardian=False, **more):
        """A Walker on the right, enemies as (x, y, seconds since seen), the others never seen."""
        spots = [{"dead": False, "at": e[:2], "age": e[2]} for e in enemies] + [{"dead": True, "at": None, "age": None}] * dead
        towers = [{"tier": 2, "lane": "greenLane", "at": [75, 25]}] + [{"tier": 1, "lane": "greenLane", "at": [75, 40]}] * guardian
        unseen = [{"dead": False, "at": None, "age": None}] * (6 - len(spots))
        return self.move(field={"me": me, "enemies": spots + unseen, "towers": towers, "mine": []}, **more)

    def test_push_a_lane_while_its_defenders_are_far_away(self):
        push = "Push the right lane"
        self.assertEqual(self.lane(), push)
        self.assertEqual(self.lane(enemies=((20, 30, 2),) * 2, dead=2), push)
        self.assertEqual(self.lane(allies=2), "Play safe")
        for why, case in {"three enemies unknown": {"enemies": ((20, 30, 2),) * 3}, "seen too long ago": {"enemies": ((20, 30, 11),) * 4},
                          "one may still be there": {"enemies": ((20, 30, 2),) * 4 + ((70, 30, 25),)},
                          "they are closer than you": {"me": (75, 64), "enemies": ((75, 61, 2),) * 4}, "you are too far": {"me": (75, 76)},
                          "its Guardian is up": {"guardian": True}, "you are not on the map": {"me": None}}.items():
            self.assertEqual(self.lane(**case), "Farm", why)
        self.assertEqual(self.lane(minute=9.5, seen=0), "Get ready for the urn")

    def defend(self, *enemies, me=(50, 60), guardian=False, **more):
        """Your Walker on the left, enemies as (x, y, seconds since seen)."""
        mine = [{"tier": 2, "lane": "yellowLane", "at": [20, 72]}] + [{"tier": 1, "lane": "yellowLane", "at": [20, 60]}] * guardian
        spots = [{"dead": False, "at": e[:2], "age": e[2]} for e in enemies]
        return self.move(field={"me": me, "enemies": spots, "towers": [], "mine": mine}, **more)

    def test_defend_a_walker_with_enemies_near_it(self):
        near, defend = (22, 62, 3), "Defend the left Walker"
        self.assertEqual(self.defend(near, near), defend)
        self.assertEqual(self.defend(near, near, rift="open"), defend)
        self.assertEqual(self.defend(near, near, allies=2), "Play safe")
        self.assertEqual(self.defend(near), "Farm")
        self.assertEqual(self.defend(near, shown=defend), defend)  # does not flicker
        self.assertEqual(self.defend((22, 62, 11), near), "Farm")  # may have left
        self.assertEqual(self.defend((22, 40, 1), near), "Farm")
        self.assertEqual(self.defend(near, near, guardian=True), "Farm")
        self.assertEqual(self.defend(near, near, me=(75, 73)), defend)  # from the opposite lane, to know it
        self.assertEqual(self.defend(near, near, me=(80, 20)), "Farm")  # too far even to be told

    def test_a_far_walker_is_announced_without_sending_you_there(self):
        far, close = [20, 72], [75, 73]
        field = {"me": (75, 73), "towers": [], "mine": [{"tier": 2, "lane": "yellowLane", "at": far}, {"tier": 2, "lane": "purpleLane", "at": close}],
                 "enemies": [{"dead": False, "at": far, "age": 1}] * 3}
        self.assertEqual(advice.threatened(field), ("Defend the left Walker", 3, False))
        field["enemies"] = field["enemies"] + [{"dead": False, "at": close, "age": 1}] * 2
        self.assertEqual(advice.threatened(field), ("Defend the right Walker", 2, True))  # the one you can reach first

    def test_no_tower_is_advised_once_they_are_all_down(self):
        ahead = lambda *tiers, me=(50, 50): self.move(enemies=3, boss=False, field={
            "me": me, "enemies": [], "mine": [], "towers": [{"tier": t, "lane": "blueLane", "at": [56, 34]} for t in tiers]})
        self.assertEqual([ahead(1, 2), ahead(2), ahead()], ["Take a tower", "Take a Walker", "Attack the base"])
        self.assertEqual(ahead(me=None), "Take a tower")  # the minimap is not read

    def test_a_lane_already_advised_does_not_flicker(self):
        three = ((20, 30, 2),) * 3
        self.assertEqual(self.lane(enemies=three, shown="Push the right lane"), "Push the right lane")
        self.assertEqual(self.lane(enemies=three, shown="Push the left lane"), "Farm")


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


class ThreatTest(unittest.TestCase):
    """H20 makes players buy Decay, H21 does not."""
    ITEMS = {**MatchupTest.ITEMS, 10: {"name": "Healbane", "cost": 1600, "slot": "vitality", "shop": True, "parts": []}}
    HEROES = MatchupTest.HEROES
    EVERYONE = {7: {"buys": 10 ** 6, "vs": {20: (10 ** 9, 1.3, -3), 21: (10 ** 9, 0.9, 0)}},
                10: {"buys": 10 ** 6, "vs": {20: (10 ** 9, 1.3, -3), 21: (10 ** 9, 0.9, 0)}}}

    def advise(self, *souls, owned=(), kills=(5, 5), wpa=0):
        enemies = [{"hero": h, "souls": s, "kills": k} for h, s, k in zip((20, 21), souls, kills)]
        mine = {**self.EVERYONE, 7: {**self.EVERYONE[7], "wpa": wpa}}
        known = enemies, {2, *owned}, self.ITEMS, self.HEROES
        return advice.advise(BUILD, *known, mine=mine, everyone=self.EVERYONE)[1], advice.answered(*known, self.EVERYONE)

    def test_only_a_dangerous_healer_calls_for_an_answer(self):
        self.assertEqual(self.advise(20000, 20000)[0], [])
        self.assertEqual(self.advise(10000, 40000)[0], [])  # the rich one does not heal
        tips = self.advise(40000, 20000)[0]
        self.assertEqual(len(tips), 1)  # one answer is enough
        self.assertIn("answers H20, ahead of the other enemies: heals a lot", tips[0][1])

    def test_kills_make_an_enemy_dangerous_too(self):
        self.assertEqual(len(self.advise(20000, 20000, kills=(15, 0))[0]), 1)
        self.assertEqual(threats.dangers([{"kills": None}, {"kills": None}]), [1, 1])

    def test_item_value_chooses_the_answer(self):
        self.assertEqual(self.advise(40000, 20000, wpa=1)[0][0][0], 7)
        self.assertEqual(self.advise(40000, 20000, wpa=-1)[0][0][0], 10)

    def test_item_value_alone_is_no_reason_to_leave_the_build(self):
        self.assertEqual(self.advise(20000, 20000, wpa=9)[0], [])
        self.assertIn("+9.0% wins on your hero", self.advise(40000, 20000, wpa=9)[0][0][1])

    def test_a_threat_around_the_limit_does_not_flicker(self):
        enemies = [{"hero": 20, "souls": 24400}, {"hero": 21, "souls": 15600}]  # danger 1.22
        self.assertEqual(threats.find(enemies, self.ITEMS, self.EVERYONE, shown=6), [])
        self.assertEqual([t["kind"] for t in threats.find(enemies, self.ITEMS, self.EVERYONE, shown=7)], ["healing"])

    def test_an_owned_answer_is_said_and_not_doubled(self):
        tips, said = self.advise(40000, 20000, owned=[10])
        self.assertEqual(tips, [])
        self.assertEqual(said, ["H20 is ahead of the other enemies (heals a lot): you already have Healbane."])
        self.assertEqual(self.advise(20000, 20000, owned=[10])[1], [])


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


class LaneTest(unittest.TestCase):
    ITEMS = {**ITEMS, 6: {"name": "Debuff Reducer", "cost": 1600, "slot": "vitality", "shop": True, "parts": []}}
    USUAL = {1: {"buys": 9000, "share": 0.5, "win": 0, "sell": None}, 5: {"buys": 900, "share": 0.1, "win": 0, "sell": (0.2, 33)},
             6: {"buys": 900, "share": 0.1, "win": 0, "sell": (0.6, 25)}}

    def tips(self, owned=(), rivals=(10,), **six):
        stats = {**self.USUAL, 6: {"buys": 400, "share": 0.2, "win": 0, **six}}
        return advice.lane_tips(BUILD, rivals, set(owned), self.ITEMS, HEROES, self.USUAL, {10: stats, 11: stats})

    def test_item_bought_more_often_on_this_lane(self):
        self.assertEqual(self.tips(), [(6, "bought 2.0x as often against Haze on your lane · 60% sell it, around 25 min")])
        self.assertEqual(len(self.tips(rivals=(10, 11))), 1)  # the same item for both

    def test_silent_when_nothing_stands_out(self):
        for tips in (self.tips(share=0.11), self.tips(buys=50), self.tips(win=-9), self.tips(owned=[6]), self.tips(rivals=()),
                     self.tips(rivals=(12,)), advice.lane_tips(BUILD, [10], set(), self.ITEMS, HEROES, {}, {10: self.USUAL})):
            self.assertEqual(tips, [])

    def test_only_old_items_the_build_does_not_use_are_sold(self):
        sell = lambda held, minute: advice.to_sell(BUILD, set(held), self.ITEMS, self.USUAL, minute)
        self.assertEqual(sell([1, 3, 5, 6], 24), [])
        self.assertEqual(sell([1, 3, 5, 6], 26), [6])
        self.assertEqual(sell([1, 3, 5, 6], 40), [6, 5])
        self.assertEqual(advice.to_sell({"categories": []}, {1, 2}, self.ITEMS, {}, 40), [])  # component of an item held

    def test_statistics(self):
        rows = [{"item_id": i, "matches": n, "wins": w, "sold": n // 2, "avg_sell_time_s": 1200} for i, n, w in
                ((1, 300, 150), (6, 100, 70), (999, 5000, 1))]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(data, "COUNTERS", Path(d) / "c"), \
                mock.patch.object(data, "download", return_value=json.dumps(rows).encode()) as get:
            for _ in range(2):  # downloaded, then read from disk
                found = data.load_lane(self.ITEMS, 14, 10)
                self.assertEqual((found[6]["share"], found[6]["win"], list(found[6]["sell"])), (0.25, 15, [0.5, 20]))
                self.assertIsNone(found[1]["sell"])  # its upgrade also counts as a sale
            self.assertEqual(get.call_count, 1)
            data.load_lane(self.ITEMS, 14)
            self.assertNotIn("enemy", get.call_args[0][0])
            self.assertEqual(get.call_count, 2)  # not the same copy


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
            asked = [c.args[0] for c in get.call_args_list]
            self.assertEqual(sum("/item-stats?" in url for url in asked), 1)
            self.assertTrue(all("&hero_ids=14" in url for url in asked))
            data.load_matchups(MatchupTest.ITEMS)
            self.assertNotIn("hero_ids", get.call_args[0][0])
            os.utime(data.COUNTERS / "14.json", (0, 0))
            get.side_effect = OSError()
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 14), found)
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 15), {})
            self.assertEqual(data.load_matchups(MatchupTest.ITEMS, 14, True), {})  # not the normal matches' copy
            self.assertIn("game_mode=street_brawl", get.call_args[0][0])

    def test_item_value_keeps_the_certain_part(self):
        rows = [{"item_id": i, "wpa_low": low, "wpa_high": high} for i, low, high in ((1, 1, 3), (2, -3, -1), (3, -1, 2))]
        self.assertEqual(data.item_values(rows), {1: 1, 2: -1, 3: 0})
        for changed in ([{"item_id": 1}], {"error": "gone"}, [{"item_id": 1, "wpa_low": None, "wpa_high": 1}]):
            self.assertRaises(ValueError, data.item_values, changed)

    def test_item_value_is_added_and_its_failure_keeps_the_matchups(self):
        values = [{"item_id": 6, "wpa_low": 1, "wpa_high": 3}, {"item_id": 999, "wpa_low": 1, "wpa_high": 3}]
        for answer, wpa in ((values, 1), ({"error": "gone"}, None)):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(data, "COUNTERS", Path(d) / "c"), \
                    mock.patch.object(data, "download", side_effect=lambda url, _: json.dumps(
                        answer if "wpa" in url else self.ROWS).encode()):
                for _ in range(2):  # downloaded, then read from disk
                    found = data.load_matchups(MatchupTest.ITEMS, 14)
                    self.assertEqual((sorted(found), found[6].get("wpa")), ([1, 6], wpa))


if __name__ == "__main__":
    unittest.main()
