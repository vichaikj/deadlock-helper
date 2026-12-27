"""Finds which enemies are a threat, and why. Pure functions: no network, no files, no window."""

import math

# kind: (what the enemy does, items bought more often against it, other items that also answer it)
# Which hero is concerned comes from real purchases, not from this list. Bullet and spirit damage are left out, as the damage
# you really take tells more: see advice.survive().
KINDS = {
    "healing": ("heals a lot", ["Healbane", "Toxic Bullets", "Decay", "Inhibitor"], ["Crippling Headshot", "Spirit Burn"]),
    "debuffs": ("damage over time and debuffs", ["Dispel Magic"], []),
    "abilities": ("big abilities to parry or silence", ["Counterspell", "Spellbreaker"], ["Silence Wave", "Silencer"]),
    "airborne": ("often in the air", ["Knockdown"], []),
    "melee": ("strong in melee", ["Rebuttal"], []),
    "mobility": ("very mobile", ["Slowing Hex"], []),
}
# shortcut: guesses, checked on a few recorded matches; tune them if threats show too often or too late.
DANGER = 1.25  # from how much above the average enemy (1) an enemy is a threat
STAY = 0.05  # lower limit for the threat the item shown first answers, so that it does not flicker
LIFT = 1.15  # and from how much more often than usual its counters are bought
LIFTS = {"healing": 1.06}  # bought against many heroes, so no one stands out as much: Victor, Nurse Harrow, Abrams, Lady Geist


def english(item):
    """The name used by the rules, whatever the game's language."""
    return item.get("en") or item["name"]


def weigh(enemies):
    """How much each enemy counts, 1 on average: a rich enemy is a bigger threat. Unknown souls count as average."""
    souls = [e["souls"] for e in enemies if e.get("souls")]
    mean = sum(souls) / len(souls) if souls else 1
    weights = [(e.get("souls") or mean) / mean for e in enemies]
    return [w * len(weights) / sum(weights) for w in weights]


def dangers(enemies):
    """Like weigh(), kills included. The 5 added kills keep the first ones of a match from deciding alone."""
    kills = [e["kills"] for e in enemies if e.get("kills") is not None]
    mean = sum(kills) / len(kills) if kills else 0
    return [w * math.sqrt((5 + (mean if e.get("kills") is None else e["kills"])) / (5 + mean))
            for w, e in zip(weigh(enemies), enemies)]


def find(enemies, items, everyone, shown=None):
    """[{"hero", "kind", "danger", "counters": {item IDs}}], most dangerous first.

    everyone: data.matchups() of all heroes; shown: the item currently suggested first.
    """
    ids = {english(v): i for i, v in items.items() if v["shop"]}
    out = []
    for danger, e in zip(dangers(enemies), enemies):
        for kind, (_, signs, others) in KINDS.items():
            lifts = [everyone[ids[n]]["vs"][e["hero"]][1] for n in signs
                     if e["hero"] in everyone.get(ids.get(n), {}).get("vs", {})]
            counters = {ids[n] for n in signs + others if n in ids}
            if danger >= DANGER - STAY * (shown in counters) and lifts and sum(lifts) / len(lifts) >= LIFTS.get(kind, LIFT):
                out.append({"hero": e["hero"], "kind": kind, "danger": danger, "counters": counters})
    return sorted(out, key=lambda t: -t["danger"])
