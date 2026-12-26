"""Tests without network or window: python test_helper.py"""
import json
import os
import struct
import tempfile
import unittest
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


class MatchupDataTest(unittest.TestCase):
    ROWS = [{"item_id": i, "bucket": b, "matches": n, "wins": w, "avg_buy_time_s": 60 * b} for i, b, n, w in
            ((6, 20, 30, 24), (1, 20, 70, 35), (6, 21, 10, 5), (1, 21, 90, 45), (999, 21, 5000, 1), (1, 22, 0, 0))]

    def test_lift_and_win(self):
        found = data.matchups(self.ROWS, MatchupTest.ITEMS)
        self.assertEqual(sorted(found), [1, 6])
        self.assertEqual((found[6]["buys"], found[6]["minute"]), (40, 20.2))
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


if __name__ == "__main__":
    unittest.main()
