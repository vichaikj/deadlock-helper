"""Tests sans réseau ni fenêtre : python test_helper.py"""
import json
import tempfile
import unittest
from pathlib import Path

import helper as h

ITEMS = {
    1: {"name": "Headshot Booster", "cost": 800, "slot": "weapon", "shop": True, "parts": []},
    2: {"name": "Headhunter", "cost": 3200, "slot": "weapon", "shop": True, "parts": [1]},
    3: {"name": "Bullet Resilience", "cost": 3200, "slot": "vitality", "shop": True, "parts": []},
    4: {"name": "Spirit Resilience", "cost": 3200, "slot": "vitality", "shop": True, "parts": []},
    5: {"name": "Weapon Shielding", "cost": 1600, "slot": "vitality", "shop": True, "parts": []},
}
HEROES = {10: {"name": "Haze", "gun": 0.8}, 11: {"name": "Kelvin", "gun": 0.15}}
BUILD = {"id": 9, "hero": 14, "name": "t", "categories": [
    {"name": "Début", "optional": False, "mods": [{"id": 1, "note": ""}, {"id": 2, "note": ""}]},
    {"name": "Vert", "optional": True, "mods": [{"id": 3, "note": ""}, {"id": 4, "note": ""}]},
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
        self.log = h.LiveLog(self.path)

    def add(self, text, now=0):
        with open(self.path, "a", encoding="utf-8", newline="") as f:
            f.write(text)
        self.log.poll(now)

    def test_ignores_what_was_there_before_start(self):
        self.log.poll(0)
        self.assertIsNone(self.log.state(0))

    def test_local_player_in_the_enemy_slot(self):
        self.add(line("friendly", [player(10), player(None)]) + line("enemy", [player(14, me=True), player(11)]))
        self.assertEqual(self.log.state(1), {"me": 14, "enemies": [{"hero": 10, "souls": 2000}], "clock": 385})

    def test_goes_stale(self):
        self.add(line("friendly", [player(14, me=True)]))
        self.assertIsNotNone(self.log.state(59))
        self.assertIsNone(self.log.state(61))

    def test_line_cut_between_two_reads(self):
        whole = line("friendly", [player(14, me=True)])
        self.add(whole[:60])
        self.assertIsNone(self.log.state(0))
        self.add(whole[60:])
        self.assertEqual(self.log.state(0)["me"], 14)

    def test_log_recreated_by_the_game(self):
        self.path.write_text("", encoding="utf-8")
        self.log.poll(0)
        self.add(line("friendly", [player(14, me=True)]))
        self.assertEqual(self.log.state(0)["me"], 14)

    def test_bad_lines_are_skipped(self):
        self.add(line("friendly", [player(14, me=True)], v=1) + "x [DMM-LIVE] {oops\n" + "x [DMM-LIVE] []\n")
        self.assertIsNone(self.log.state(0))

    def test_new_match_forgets_old_teams(self):
        self.add(line("friendly", [player(14, me=True)], "30:00") + line("enemy", [player(10)], "30:00"))
        self.add(line("friendly", [player(14, me=True)], "0:05"))
        self.assertEqual(self.log.state(0)["enemies"], [])

    def test_souls(self):
        for text, want in (("741", 741), ("2.0k", 2000), ("12,5k", 12500), ("1,234", 1234), (None, None), ("?", None)):
            self.assertEqual(h.parse_souls(text), want, text)


class AdviceTest(unittest.TestCase):
    def test_upgrade_completes_its_component(self):
        self.assertEqual(h.next_item(BUILD, set(), ITEMS)[0]["id"], 1)
        self.assertEqual(h.next_item(BUILD, {1}, ITEMS)[0]["id"], 2)
        self.assertIsNone(h.next_item(BUILD, {2}, ITEMS))

    def test_component_is_deducted_from_price(self):
        self.assertEqual(h.remaining_cost(2, set(), ITEMS), 3200)
        self.assertEqual(h.remaining_cost(2, {1}, ITEMS), 2400)

    def test_richest_enemy_decides(self):
        rich_gun = [{"hero": 10, "souls": 20000}, {"hero": 11, "souls": 5000}]
        rich_spirit = [{"hero": 10, "souls": 5000}, {"hero": 11, "souls": 20000}]
        self.assertEqual(h.advise(BUILD, rich_gun, set(), ITEMS, HEROES)[1][0][0], 3)  # le build passe avant le moins cher
        self.assertEqual(h.advise(BUILD, rich_spirit, set(), ITEMS, HEROES)[1][0][0], 4)

    def test_player_choice_and_owned_items_win(self):
        enemies = [{"hero": 11, "souls": None}]
        self.assertEqual([i for i, _ in h.advise(BUILD, enemies, {3}, ITEMS, HEROES, "gun")[1]], [5])

    def test_no_known_enemy(self):
        self.assertEqual(h.advise(BUILD, [{"hero": 777, "souls": 1}], set(), ITEMS, HEROES), (None, []))


if __name__ == "__main__":
    unittest.main()
