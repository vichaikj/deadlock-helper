"""Decides what to buy. Pure functions: no network, no files, no window."""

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
