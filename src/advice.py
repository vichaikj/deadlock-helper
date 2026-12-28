"""Decides what to buy and what to do. Pure functions: no network, no files, no window."""

import math

import threats
from data import by_name, plain
from threats import english, weigh

ANTI = {
    "gun": ["Weapon Shielding", "Bullet Resilience", "Metal Skin", "Plated Armor"],
    "spirit": ["Spirit Shielding", "Spirit Resilience", "Counterspell", "Spellbreaker"],
}
LABEL = {"gun": "bullet", "spirit": "spirit"}
# Only used to explain a suggestion: the choice itself comes from real matches.
THREAT = {
    "Dispel Magic": "damage over time and debuffs",
    "Knockdown": "airborne enemies and ultimates to interrupt",
    "Counterspell": "big abilities to parry",
    "Slowing Hex": "very mobile enemies",
    "Decay": "healing",
}

# Weights of the ranking, all in the same unit: one point is about 1% more wins.
# BUY_POINTS was fitted on Holliday (one 10-day period predicting the next).
# shortcut: the others are chosen by hand from sample teams; tune them on the recorded matches.
BUY_POINTS = 1  # for an item bought 2.7 times (e) as often against an enemy
DAMAGE_POINTS = 5  # for taking 100% of one damage type rather than an even mix
MIN_POINTS = 1.5  # below, nothing stands out: better follow the build
THREAT_POINTS = 2  # for the best answer to an enemy who is a threat, times the danger (1 is an average enemy)
BUILD_POINTS = 2.5  # for the next item of the build: the match must clearly justify buying something else first
STEP_POINTS = 0.75  # lost by each following item of the build
STAY_POINTS = 0.4  # for the item already shown first, so that it does not flicker
EARLY_POINTS, LATE_POINTS = 0.4, 0.15  # lost per minute
MIN_BUYS = 0.01  # rarer than this, compared with the hero's most bought item, it does not suit the hero
# Wins on one hero are noisy: under 30,000 purchases, all heroes' result weighs more. Measured between two 10-day periods.
TRUST_BUYS = 30000
# shortcut: a guess. Damage taken at which the measurement weighs as much as the estimate; tune if advice reacts too slowly.
TRUST_DAMAGE = 2000
# shortcut: a guess, checked on a few recorded matches. From about 70% of one damage type (0 is an even mix, 0.5 a single
# type), a first defense goes before damage; raise it if that advice comes too often.
SURVIVE_LEAN = 0.2
T4_COST = 6400
# Street Brawl. Enhanced: extra wins over the same item, by price, measured on 470,000 choices on Holliday.
# shortcut: one hero only; measure the others if the advice looks wrong for them.
ENHANCED_POINTS = {800: 0.7, 1600: 1.3, 3200: 1.9, 6400: 1.6}
# Share of an item's result against an enemy that comes back in the next 14 days, measured on 5 heroes (0.2 to 0.4).
# A single hero's own result against an enemy does not come back at all (0.02), so it is left out.
RIVAL_SHARE = 0.35
# The item's wins on your hero do come back (0.9): all heroes' result only matters for rare items.
DRAFT_TRUST_BUYS = 10000  # shortcut: estimated from the noise of a win rate, not fitted; tune it if rare items look wrong
CLOSE_POINTS = 0.3  # shortcut: a guess, about the noise of two win rates; below, the first two choices are equally good
BONUS_POINTS = 2  # shortcut: a guess, for each item given with the choice; the statistics do not record them
# shortcut: guesses, checked on a few pairs of heroes; tune them if the lane advice comes too often or never.
LANE_LIFT = 1.2  # bought this much more often against the enemy of your lane
LANE_BUYS = 150  # fewer purchases are noise
LANE_COST = 1600  # the most to spend on an item you may sell later
SELL_SHARE = 1 / 3  # from which an item is said to be usually sold
SELL_MINUTE = 28  # when to sell an item without statistics on it
# shortcut: guesses, met 0 to 4 times in six recorded matches; tune them if this advice comes too often or never.
KILLS_AHEAD = 3  # dead enemies to go for the Rejuvenator or a lane
DEATHS_APART = 2  # with this many more dead than on the other team
KILLS_TO_END = 5  # dead enemies to go for the base rather than the mid boss, from LATE_MINUTE
# shortcut: guesses, in minutes; tune them on recorded matches.
SHORT_DEATHS = 8  # before, a dead player is back in less than 15 s: too soon to take or lose anything
BOSS_MINUTE = 20  # before, a tower or a Walker is worth more than the mid boss
LANE_END = 10
READY_MINUTES = 1  # to push the wave, shop and walk to the urn
RIFT_READY = 0.5  # the same for the rift: shorter, as its time is only known within 2 min
# From the patch notes of 2026-06-30, except the first rift, from guides: .claude/skills/macro-review/macro.md
FIRST_URN, URN_EVERY = 10, 5
FIRST_RIFT, RIFT_GAP = (10, 12), (6, 8)  # earliest and latest minute; then the minutes since the previous one
# shortcut: guesses, in % of the minimap, seconds and players; tune them on recorded matches, which keep "field".
FAR = 35  # from a Walker, an enemy this far comes too late to defend it
TOO_FAR = 50  # from a Walker, you would arrive too late to attack or defend it
HEARD = 65  # from your Walker, you are still told that it is attacked: the side lanes are about 55 apart
NEAR, ATTACKERS = 18, 2  # this many enemies this close to your Walker attack it, or are about to
JUST_SEEN = 10  # an enemy seen longer ago may be anywhere
MAYBE_THERE = 30  # but one last seen near the Walker may still be there, standing still
AWAY = 4  # enemies dead or just seen far away, the others being unknown
LATE_MINUTE = 30  # stage() from which T4 items are usually bought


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


def main_items(build, owned, items):
    """IDs still to buy in the main part of the build, in the author's order."""
    done = covered(owned, items)
    return [m["id"] for c in build["categories"] if not c["optional"] for m in c["mods"]
            if m["id"] in items and m["id"] not in done]


def stage(match):
    """How far you are, in minutes of a usual match: being 20% richer than the average player counts as 20% more time."""
    if not match or match["clock"] is None:
        return None
    souls = [p["souls"] for p in (match["me"], *match["allies"], *match["enemies"]) if p["souls"]]
    lead = match["me"]["souls"] * len(souls) / sum(souls) if match["me"]["souls"] else 1
    return match["clock"] / 60 * min(1.4, max(0.7, lead))


def rift_expected(minute, last):
    """Whether the next rift may open soon. last: the minute the previous one was announced, None if it was not seen."""
    start, end = FIRST_RIFT if last is None else (last + gap for gap in RIFT_GAP)
    return start - RIFT_READY <= minute < end


def exposed(towers):
    """[(place, side of the minimap)] of the Walkers whose Guardian is down. towers: "towers" or "mine" of LiveLog.state()["field"]."""
    guarded = {t["lane"] for t in towers if t["tier"] == 1}
    return [(t["at"], "left" if t["at"][0] < 38 else "right" if t["at"][0] > 62 else "middle")
            for t in towers if t["tier"] == 2 and t["at"] and t["lane"] and t["lane"] not in guarded]


def threatened(field, shown=None):
    """(advice, enemies near it, whether you can arrive in time) for your attacked Walker, None without one. field, shown: see open_lane().

    A Walker you can reach goes first, then the one with the most enemies around it.
    """
    if not field or not field["me"]:
        return None
    found = []
    for walker, side in exposed(field["mine"]):
        near = sum(not e["dead"] and bool(e["at"]) and e["age"] <= JUST_SEEN and math.dist(e["at"], walker) <= NEAR for e in field["enemies"])
        advice = f"Defend the {side} Walker"
        mine = math.dist(field["me"], walker)
        if near >= ATTACKERS - (advice == shown) and mine <= HEARD:
            found.append((mine <= TOO_FAR, near, advice))
    return max(found)[::-1] if found else None


def open_lane(field, shown=None):
    """(advice, enemies away) for the nearest lane where a Walker can be attacked, None without one. field: LiveLog.state()["field"].

    shown: the current advice. If it is that lane, one enemy fewer is enough, so that the advice does not flicker.
    """
    if not field or not field["me"]:
        return None
    found = []
    for walker, side in exposed(field["towers"]):
        spots = [(math.dist(e["at"], walker), e["age"]) for e in field["enemies"] if not e["dead"] and e["at"]]
        away = sum(e["dead"] for e in field["enemies"]) + sum(d > FAR and age <= JUST_SEEN for d, age in spots)
        mine = math.dist(field["me"], walker)
        advice = f"Push the {side} lane"
        if (away >= AWAY - (advice == shown) and all(d > max(FAR, mine) for d, age in spots if age <= MAYBE_THERE)
                and mine <= TOO_FAR):
            found.append((mine, advice, away))
    return min(found)[1:] if found else None


def next_move(match, shown=None):
    """What to do now on the map, as (advice, reason). match: LiveLog.state(). shown: the current advice."""
    minute = None if match["clock"] is None else match["clock"] / 60
    if match["me"]["dead"] and minute != 0:  # while loading, players are read as dead
        return "You are dead", "Choose your next item."
    down, lost = (sum(bool(p["dead"]) for p in match[side]) for side in ("enemies", "allies"))
    if minute is not None and minute < SHORT_DEATHS:
        down = lost = 0
    ahead = down >= KILLS_AHEAD and down - lost >= DEATHS_APART
    if ahead and down >= KILLS_TO_END and minute is not None and minute >= LATE_MINUTE:
        return "Attack the base", (f"{down} enemies are dead, almost nobody can defend: push together with your troopers, "
                                   "Shrines first, then the Patron. Back out when they return.")
    if ahead and match["boss"] and minute is not None and minute >= BOSS_MINUTE:
        return "Take the Rejuvenator", f"{down} enemies are dead, few can stop you: kill the mid boss together, then punch its 3 crystals."
    if lost - down >= DEATHS_APART:
        return "Play safe", f"{lost} allies are dead, you would fight outnumbered: clear the waves near your towers until they are back."
    attack = threatened(match["field"], shown)
    if attack and not attack[2]:
        return attack[0], (f"{attack[1]} enemies were just seen near it, but you may arrive too late. Warn your team. "
                           "If nobody can go, take something on your side of the map.")
    if attack:
        return attack[0], (f"{attack[1]} enemies were just seen near it. Go there with your team and clear their wave: "
                           "without troopers, they hurt it much less. Do not fight alone.")
    if match["rift"] == "open":
        return "Go to the rift", "Open now, see your minimap: capture it together, then follow its troopers to the enemy tower."
    if match["rift"]:
        return "Go to the rift", "It opens in a few seconds, see your minimap: be there with your team."
    lane = open_lane(match["field"], shown) if minute is not None and minute >= LANE_END else None
    if lane:
        return lane[0], (f"{lane[1]} enemies are dead or were just seen far away. Bring your wave to the Walker, then attack it with "
                         "your troopers. Leave if enemies come.")
    if ahead:
        field = match["field"]
        left = {t["tier"] for t in field["towers"]} if field and field["me"] else {1, 2}  # Guardians and Walkers, both if unknown
        if not left:
            return "Attack the base", (f"{down} enemies are dead, few can defend, and their Walkers are all down: push together with your "
                                       "troopers. Back out when they return.")
        return "Take a tower" if 1 in left else "Take a Walker", (
            f"{down} enemies are dead, few can defend: push a lane together, with your troopers. A Walker gives everyone an item slot.")
    if minute is not None:
        urn = math.ceil(minute / URN_EVERY) * URN_EVERY
        if urn >= FIRST_URN and 0 < urn - minute <= READY_MINUTES:
            return "Get ready for the urn", (f"It appears at {urn}:00. Push your wave and shop now, then one player carries it "
                                             "across the map.")
        if rift_expected(minute, match["rift_seen"]):
            return "Get ready for the rift", "It opens soon on a side lane. Push your wave and shop now, to be there first."
        if minute < LANE_END:
            return "Farm your lane", ("Finish the troopers and shoot the souls that fly up. Wave at the enemy tower? "
                                      "Take the nearest camp or crates.")
    return "Farm", "Wave first, then the nearest camp, then the next wave: missing a wave costs more than a camp gives."


def is_late(build, owned, items, now):
    """Time to choose T4 items: by the clock, or because the main build has nothing cheaper left."""
    return (now or 0) >= LATE_MINUTE or all(items[i]["cost"] >= T4_COST for i in main_items(build, owned, items))


def timing_points(usual, now):
    """Penalty for an item bought much earlier or later than usual. An average hides a wide spread, hence the margins."""
    return -max(0, usual - now - 6) * EARLY_POINTS - max(0, now - usual - 15) * LATE_POINTS


def matchup_points(item_id, enemies, weights, mine, everyone):
    """[(points, enemy, lift)] of an item against each enemy. mine, everyone: data.matchups()."""
    out = []
    for w, e in zip(weights, enemies):
        buys, lift, win = mine.get(item_id, {}).get("vs", {}).get(e["hero"], (0, 1, 0))
        usual = everyone.get(item_id, {}).get("vs", {}).get(e["hero"], (0, 1, 0))[2]
        win = (buys * win + TRUST_BUYS * usual) / (buys + TRUST_BUYS)
        out.append((w * (win + BUY_POINTS * math.log(lift)), e["hero"], lift))
    return out


def damage_lean(known, heroes, taken):
    """Above 0: mostly bullets, below 0: mostly spirit, from -0.5 to 0.5."""
    gun = sum(w * heroes[e["hero"]]["gun"] for w, e in zip(weigh(known), known)) / len(known) if known else 0
    # The estimate ranks heroes well but is low overall, so it is compared with the average hero.
    usual = sum(h["gun"] for h in heroes.values()) / len(heroes)
    bullets, total = taken
    return ((gun - usual if known else 0) * TRUST_DAMAGE + bullets - total / 2) / (TRUST_DAMAGE + total)


def build_minute(build, owned, items, mine):
    """Without a clock, you are where the build is."""
    return next((mine.get(i, {}).get("minute") for i in main_items(build, owned, items)), None)


def survive(build, enemies, owned, items, heroes, taken, mine=None, everyone=None, now=None):
    """Damage or defense first? (defensive item to buy before the build or None, the answer in words).

    Wins cannot tell: defense is mostly bought in losing matches. So this only looks at the damage you really took.
    """
    if taken[1] <= TRUST_DAMAGE:
        return None, ""  # not enough damage read
    stats = mine or everyone or {}
    now = build_minute(build, owned, items, stats) if now is None else now
    lean = damage_lean([e for e in enemies if e["hero"] in heroes], heroes, taken)
    if abs(lean) < SURVIVE_LEAN:
        return None, "Damage or defense? No damage type dominates: follow the ranking."
    kind = "gun" if lean > 0 else "spirit"
    share = (taken[0] if lean > 0 else taken[1] - taken[0]) / taken[1]
    against = [i for i, v in items.items() if v["shop"] and english(v) in ANTI[kind]]
    have = [items[i]["name"] for i in against if i in covered(owned, items)]
    if have:
        return None, f"Damage or defense? You already have {', '.join(have)} against {LABEL[kind]}: damage first."
    if now is None or not any("minute" in stats.get(i, {}) for i in against):
        return None, f"Damage or defense? Nothing against {LABEL[kind]} yet, but the statistics to choose it are missing."
    # Not much earlier than usual, nor much later if possible; then the one your hero buys most.
    ready = [i for i in against if "minute" in stats.get(i, {}) and stats[i]["minute"] - now <= 6]
    if not ready:
        return None, f"Damage or defense? Nothing against {LABEL[kind]} yet, but it is early: damage first."
    best = max(ready, key=lambda i: (min(-1, timing_points(stats[i]["minute"], now)), stats[i]["buys"]))
    return best, f"survive first: {share:.0%} of the damage you take is {LABEL[kind]} and you have nothing against it"


def answered(enemies, owned, items, heroes, everyone=None):
    """Threats you already have an answer to, in words."""
    known, done = [e for e in enemies if e["hero"] in heroes], covered(owned, items)
    return [f"{heroes[t['hero']]['name']} is ahead of the other enemies ({threats.KINDS[t['kind']][0]}): you already have "
            + ", ".join(sorted(items[i]["name"] for i in t["counters"] & done)) + "."
            for t in threats.find(known, items, everyone or {}) if t["counters"] & done]


def advise(build, enemies, owned, items, heroes, taken=(0, 0), mine=None, everyone=None, now=None, shown=None, t4=False):
    """Returns (enemies' bullet share or None, [(item_id, reason)]), best purchase first, build included.

    enemies: [{"hero", "souls", "kills"}], kills being optional; taken: LiveLog.taken(); mine, everyone: data.matchups() of your hero and of all heroes;
    now: stage(); shown: the item currently shown first.
    t4: only the T4 items the main build leaves you to choose, compared on this enemy team alone. The build's options are
    then always kept: they suit it, whereas another item must still stand out.
    """
    known = [e for e in enemies if e["hero"] in heroes]
    mine, everyone, weights = mine or {}, everyone or {}, weigh(known)
    gun = sum(w * heroes[e["hero"]]["gun"] for w, e in zip(weights, known)) / len(known) if known else None
    lean = damage_lean(known, heroes, taken)
    measured = taken[1] > TRUST_DAMAGE
    main = main_items(build, owned, items)
    now = build_minute(build, owned, items, mine) if now is None else now
    urgent, verdict = (None, "") if t4 else survive(build, enemies, owned, items, heroes, taken, mine, everyone, now)

    if t4 and not (known and (mine or everyone)):
        return gun, []  # nothing to compare them on

    done = covered(owned, items)
    in_build = {m["id"] for c in build["categories"] for m in c["mods"]}
    most = max((v["buys"] for v in mine.values()), default=0)
    active = [t for t in threats.find(known, items, everyone, shown) if not t["counters"] & done]
    scores = {}  # item -> (points, matchup_points(), points for the damage type)
    for i, item in items.items():
        if t4 and (item["cost"] != T4_COST or i in main):
            continue
        following = i in main[:1]  # always kept: the author chose it
        # Event and Street Brawl items cannot be bought in a normal match.
        if not following and (not item["shop"] or i in done or item["cost"] >= 9999 or english(item).startswith("upgrade_")):
            continue
        if not following and i != urgent and (covered([i], items) - {i}) & set(main):
            continue  # the build buys a component of it first
        versus = matchup_points(i, known, weights, mine, everyone)
        demand = math.prod(lift for _, _, lift in versus)
        if mine and i != urgent and i not in in_build and mine.get(i, {}).get("buys", 0) * demand < MIN_BUYS * most:
            continue
        # An answer to a threat is mostly bought when that enemy is winning: losing with it is not held against it.
        facing = {t["hero"] for t in active if i in t["counters"]}
        versus = [(max(p, w * BUY_POINTS * math.log(lift)) if hero in facing else p, hero, lift)
                  for w, (p, hero, lift) in zip(weights, versus)]
        kind = next((k for k, names in ANTI.items() if english(item) in names), None)
        damage = DAMAGE_POINTS * {"gun": lean, "spirit": -lean, None: 0}[kind]
        points = damage + sum(p for p, _, _ in versus) + STAY_POINTS * (i == shown) + mine.get(i, {}).get("wpa", 0)
        if i in main:
            points += BUILD_POINTS - STEP_POINTS * main.index(i)
        if not following and not t4 and now is not None and "minute" in mine.get(i, {}):
            points += timing_points(mine[i]["minute"], now)
        scores[i] = points, versus, damage

    answers = {}  # item -> the threats it answers: one item per threat is enough
    for t in active:
        if best := max(t["counters"] & set(scores), key=lambda i: scores[i][0], default=None):
            answers.setdefault(best, []).append(t)

    found = []
    for i, (points, versus, damage) in scores.items():
        item, following = items[i], i in main[:1]
        points += THREAT_POINTS * max((t["danger"] for t in answers.get(i, [])), default=0)
        # An item that is good in any match is no reason to leave the build: its value only ranks it among the others.
        value = mine.get(i, {}).get("wpa", 0)
        edge = points - max(value, 0)
        # Without statistics, only the damage type is known: a third of the points are within reach.
        if not following and i != urgent and not (t4 and i in in_build) and edge < (MIN_POINTS if mine or everyone else MIN_POINTS / 3):
            continue
        why = ["next in your build"] if following else ["later in your build"] if i in main else []
        if i == urgent:
            why.insert(0, verdict)
        why += [f"answers {heroes[t['hero']]['name']}, ahead of the other enemies: {threats.KINDS[t['kind']][0]}" for t in answers.get(i, [])]
        against = sorted((v for v in versus if v[0] >= 0.15), reverse=True)
        if against:
            text = "against " + ", ".join(heroes[hero]["name"] for _, hero, _ in against[:3])
            if english(item) in THREAT:
                text += ": " + THREAT[english(item)]
            top = max(against[:3], key=lambda v: v[2])
            if top[2] >= 1.1:
                text += f" · bought {top[2]:.1f}x as often against {heroes[top[1]]['name']}"
            why.append(text)
        if damage >= 0.3 and i != urgent:
            why.append(f"{'you take' if measured else 'this team deals'} more {LABEL['gun' if lean > 0 else 'spirit']} damage than usual")
        if value >= 1:
            why.append(f"+{value:.1f}% wins on your hero")
        if t4 and edge < MIN_POINTS:
            why.append("no clear edge against the whole team")
        found.append((i == urgent, points, i, " · ".join(why) + ("" if i in in_build else " (not in build)")))
    return gun, [f[2:] for f in sorted(found, reverse=True)[:3 if t4 else 4]]


def lane_tips(build, rivals, owned, items, heroes, usual, lanes):
    """[(item_id, reason)]: for each enemy on your lane (rivals), the cheap item bought clearly more often against them.

    Kept apart from advise(): such an item may be sold later, so it is no step of the build.
    usual, lanes[enemy]: data.load_lane() of your hero, on any lane and against that enemy.
    """
    done, planned, found = covered(owned, items), set(main_items(build, owned, items)), {}
    for enemy in rivals:
        stats, good = lanes.get(enemy) or {}, {}
        most = max((v["buys"] for v in stats.values()), default=0)
        for i, v in stats.items():
            if i not in usual or i not in items or items[i]["cost"] > LANE_COST or v["buys"] < max(LANE_BUYS, MIN_BUYS * most):
                continue
            lift, margin = v["share"] / usual[i]["share"], 100 / math.sqrt(v["buys"])  # two standard errors of a win rate
            if lift >= LANE_LIFT and v["win"] - usual[i]["win"] > -margin:  # not clearly worse than on other lanes
                good[i] = lift
        if not good or done & set(good):
            continue  # one answer per enemy is enough
        best = max(good, key=good.get)
        found.setdefault(best, []).append(f"bought {good[best]:.1f}x as often against {heroes.get(enemy, {}).get('name', '?')} on your lane")
    out = []
    for i, why in found.items():
        share, minute = usual[i]["sell"] or (0, 0)
        if i in planned:
            why.append("later in your build")
        elif share >= SELL_SHARE:
            why.append(f"{share:.0%} sell it, around {minute:.0f} min")
        out.append((i, " · ".join(why)))
    return out


def to_sell(build, held, items, usual, minute):
    """Cheap items you hold that have done their time: neither in the build nor a component of it or of another item held."""
    kept = covered([m["id"] for c in build["categories"] for m in c["mods"]], items)
    for i in held:
        kept |= covered([i], items) - {i}
    return sorted((i for i in held - kept if items[i]["cost"] <= LANE_COST
                   and minute >= (usual.get(i, {}).get("sell") or (0, SELL_MINUTE))[1]), key=lambda i: items[i]["name"])


def draft_points(item_id, enemies, weights, items, mine, everyone):
    """Like matchup_points(), for Street Brawl: [(points, enemy)].

    Expensive items do better against some enemies and cheap ones worse, whatever the item: compare at the same price.
    """
    out = []
    for w, e in zip(weights, enemies):
        same = [v["vs"][e["hero"]] for i, v in everyone.items()
                if i in items and items[i]["cost"] == items[item_id]["cost"] and e["hero"] in v["vs"]]
        win = everyone.get(item_id, {}).get("vs", {}).get(e["hero"], (0, 1, None))[2]
        if win is not None:
            win -= sum(buys * x for buys, _, x in same) / sum(buys for buys, _, _ in same)
        lift = mine.get(item_id, {}).get("vs", {}).get(e["hero"], (0, 1, 0))[1]
        out.append((w * (RIVAL_SHARE * (win or 0) + BUY_POINTS * math.log(lift)), e["hero"]))
    return out


def rank_draft(options, enemies, items, heroes, mine=None, everyone=None):
    """Street Brawl choices as [(item_id, name, points, reason)], best first; item_id and points are None if unknown.

    options: LiveLog.draft(); mine, everyone: data.matchups() of your hero and of all heroes, in Street Brawl.
    shortcut: a rare or legendary item gets no points of its own, only its own wins, since the statistics do not record
    which choices were rare; add some if they ever do.
    """
    known = [e for e in enemies if e["hero"] in heroes]
    mine, everyone, weights = mine or {}, everyone or {}, weigh(known)
    ids = by_name(items)
    found = []
    for option in options:
        i = ids.get(plain(option["name"]))
        why = [tag for tag in ("legendary", "rare", "enhanced") if option.get(tag)]
        bonus = option.get("bonus") or 0
        if bonus:
            why.append(f"+{bonus} bonus item{'s' * (bonus > 1)}")
        if i is None:
            found.append((None, option["name"] or "?", None, " · ".join([*why, "not recognized: compare it yourself"])))
            continue
        own, usual = mine.get(i, {}), everyone.get(i, {})
        buys = own.get("buys", 0)
        wins = (buys * own.get("win", 0) + DRAFT_TRUST_BUYS * usual.get("win", 0)) / (buys + DRAFT_TRUST_BUYS)
        versus = draft_points(i, known, weights, items, mine, everyone)
        points = wins + sum(p for p, _ in versus) + BONUS_POINTS * bonus
        if option.get("enhanced"):
            points += ENHANCED_POINTS.get(items[i]["cost"], 0)
        if own or usual:
            why.append(f"{wins:+.1f}% wins {'on your hero' if own else 'on all heroes'}")
        for word, sign in ("good", 1), ("weak", -1):
            against = sorted((v for v in versus if v[0] * sign >= 0.15), key=lambda v: -v[0] * sign)[:3]
            if against:
                why.append(f"{word} against " + ", ".join(heroes[hero]["name"] for _, hero in against))
        found.append((i, items[i]["name"], points, " · ".join(why)))
    found.sort(key=lambda f: (f[2] is None, -(f[2] or 0)))
    if (mine or everyone) and len(found) > 1 and found[1][2] is not None and found[0][2] - found[1][2] < CLOSE_POINTS:
        i, name, points, why = found[0]
        found[0] = i, name, points, " · ".join(filter(None, [why, f"close call with {found[1][1]}"]))
    return found
