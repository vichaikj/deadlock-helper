"""Decides what to buy. Pure functions: no network, no files, no window."""

import math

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
BUILD_POINTS = 2.5  # for the next item of the build: the match must clearly justify buying something else first
STEP_POINTS = 0.75  # lost by each following item of the build
STAY_POINTS = 0.4  # for the item already shown first, so that it does not flicker
EARLY_POINTS, LATE_POINTS = 0.4, 0.15  # lost per minute
MIN_BUYS = 0.01  # rarer than this, compared with the hero's most bought item, it does not suit the hero
# Wins on one hero are noisy: under 30,000 purchases, all heroes' result weighs more. Measured between two 10-day periods.
TRUST_BUYS = 30000
# shortcut: a guess. Damage taken at which the measurement weighs as much as the estimate; tune if advice reacts too slowly.
TRUST_DAMAGE = 2000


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


def timing_points(usual, now):
    """Penalty for an item bought much earlier or later than usual. An average hides a wide spread, hence the margins."""
    return -max(0, usual - now - 6) * EARLY_POINTS - max(0, now - usual - 15) * LATE_POINTS


def weigh(enemies):
    """How much each enemy counts, 1 on average: a rich enemy is a bigger threat. Unknown souls count as average."""
    souls = [e["souls"] for e in enemies if e.get("souls")]
    mean = sum(souls) / len(souls) if souls else 1
    weights = [(e.get("souls") or mean) / mean for e in enemies]
    return [w * len(weights) / sum(weights) for w in weights]


def matchup_points(item_id, enemies, weights, mine, everyone):
    """[(points, enemy, lift)] of an item against each enemy. mine, everyone: data.matchups()."""
    out = []
    for w, e in zip(weights, enemies):
        buys, lift, win = mine.get(item_id, {}).get("vs", {}).get(e["hero"], (0, 1, 0))
        usual = everyone.get(item_id, {}).get("vs", {}).get(e["hero"], (0, 1, 0))[2]
        win = (buys * win + TRUST_BUYS * usual) / (buys + TRUST_BUYS)
        out.append((w * (win + BUY_POINTS * math.log(lift)), e["hero"], lift))
    return out


def advise(build, enemies, owned, items, heroes, taken=(0, 0), mine=None, everyone=None, now=None, shown=None):
    """Returns (enemies' bullet share or None, [(item_id, reason)]), best purchase first, build included.

    enemies: [{"hero", "souls"}]; taken: LiveLog.taken(); mine, everyone: data.matchups() of your hero and of all heroes;
    now: stage(); shown: the item currently shown first.
    """
    known = [e for e in enemies if e["hero"] in heroes]
    mine, everyone, weights = mine or {}, everyone or {}, weigh(known)
    gun = sum(w * heroes[e["hero"]]["gun"] for w, e in zip(weights, known)) / len(known) if known else None
    # The estimate ranks heroes well but is low overall, so it is compared with the average hero.
    usual = sum(h["gun"] for h in heroes.values()) / len(heroes)
    bullets, total = taken
    lean = ((gun - usual if known else 0) * TRUST_DAMAGE + bullets - total / 2) / (TRUST_DAMAGE + total)  # above 0: mostly bullets
    measured = total > TRUST_DAMAGE
    main = main_items(build, owned, items)
    if now is None and main:  # no clock: you are where the build is
        now = mine.get(main[0], {}).get("minute")

    done = covered(owned, items)
    in_build = {m["id"] for c in build["categories"] for m in c["mods"]}
    most = max((v["buys"] for v in mine.values()), default=0)
    found = []
    for i, item in items.items():
        following = i in main[:1]  # always kept: the author chose it
        # Event and Street Brawl items cannot be bought in a normal match.
        if not following and (not item["shop"] or i in done or item["cost"] >= 9999 or item["name"].startswith("upgrade_")):
            continue
        if not following and (covered([i], items) - {i}) & set(main):
            continue  # the build buys a component of it first
        versus = matchup_points(i, known, weights, mine, everyone)
        demand = math.prod(lift for _, _, lift in versus)
        if mine and i not in in_build and mine.get(i, {}).get("buys", 0) * demand < MIN_BUYS * most:
            continue
        kind = next((k for k, names in ANTI.items() if item["name"] in names), None)
        damage = DAMAGE_POINTS * {"gun": lean, "spirit": -lean, None: 0}[kind]
        points = damage + sum(p for p, _, _ in versus) + STAY_POINTS * (i == shown)
        if i in main:
            points += BUILD_POINTS - STEP_POINTS * main.index(i)
        if not following and now is not None and "minute" in mine.get(i, {}):
            points += timing_points(mine[i]["minute"], now)
        # Without statistics, only the damage type is known: a third of the points are within reach.
        if not following and points < (MIN_POINTS if mine or everyone else MIN_POINTS / 3):
            continue
        why = ["next in your build"] if following else ["later in your build"] if i in main else []
        against = sorted((v for v in versus if v[0] >= 0.15), reverse=True)
        if against:
            text = "against " + ", ".join(heroes[hero]["name"] for _, hero, _ in against[:3])
            if item["name"] in THREAT:
                text += ": " + THREAT[item["name"]]
            top = max(against[:3], key=lambda v: v[2])
            if top[2] >= 1.1:
                text += f" · bought {top[2]:.1f}x as often against {heroes[top[1]]['name']}"
            why.append(text)
        if damage >= 0.3:
            why.append(f"{'you take' if measured else 'this team deals'} more {LABEL[kind]} damage than usual")
        found.append((points, i, " · ".join(why) + ("" if i in in_build else " (not in build)")))
    return gun, [f[1:] for f in sorted(found, reverse=True)[:4]]
