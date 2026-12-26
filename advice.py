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
# shortcut: the next two are chosen by hand from sample teams; tune them on the recorded matches.
BUY_POINTS = 1  # for an item bought 2.7 times (e) as often against an enemy
DAMAGE_POINTS = 5  # for taking 100% of one damage type rather than an even mix
MIN_POINTS = 1.5  # below, nothing stands out: better follow the build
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


def next_item(build, owned, items):
    done = covered(owned, items)
    for c in build["categories"]:
        if not c["optional"]:
            for m in c["mods"]:
                if m["id"] in items and m["id"] not in done:
                    return m, c["name"]
    return None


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


def advise(build, enemies, owned, items, heroes, taken=(0, 0), mine=None, everyone=None):
    """Returns (enemies' bullet share, [(item_id, reason)]), best item first.

    enemies: [{"hero", "souls"}]; taken: LiveLog.taken(); mine, everyone: data.matchups() of your hero and of all heroes.
    """
    known = [e for e in enemies if e["hero"] in heroes]
    if not known:
        return None, []
    mine, everyone, weights = mine or {}, everyone or {}, weigh(known)
    gun = sum(w * heroes[e["hero"]]["gun"] for w, e in zip(weights, known)) / len(known)
    # The estimate ranks heroes well but is low overall, so it is compared with the average hero.
    usual = sum(h["gun"] for h in heroes.values()) / len(heroes)
    bullets, total = taken
    lean = ((gun - usual) * TRUST_DAMAGE + bullets - total / 2) / (TRUST_DAMAGE + total)  # above 0: mostly bullets
    measured = total > TRUST_DAMAGE

    done = covered(owned, items)
    in_build = {m["id"] for c in build["categories"] for m in c["mods"]}
    most = max((v["buys"] for v in mine.values()), default=0)
    found = []
    for i, item in items.items():
        # Event and Street Brawl items cannot be bought in a normal match.
        if not item["shop"] or i in done or item["cost"] >= 9999 or item["name"].startswith("upgrade_"):
            continue
        versus = matchup_points(i, known, weights, mine, everyone)
        demand = math.prod(lift for _, _, lift in versus)
        if mine and i not in in_build and mine.get(i, {}).get("buys", 0) * demand < MIN_BUYS * most:
            continue
        kind = next((k for k, names in ANTI.items() if item["name"] in names), None)
        damage = DAMAGE_POINTS * {"gun": lean, "spirit": -lean, None: 0}[kind]
        points = damage + sum(p for p, _, _ in versus)
        # Without statistics, only the damage type is known: a third of the points are within reach.
        if points < (MIN_POINTS if mine or everyone else MIN_POINTS / 3):
            continue
        why = []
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
    return gun, [f[1:] for f in sorted(found, reverse=True)[:3]]
