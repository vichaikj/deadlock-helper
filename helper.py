"""Deadlock Helper : suit un build et conseille des items défensifs, dans une fenêtre au premier plan.

Lit seulement console.log (écrit par le jeu) et l'API publique deadlock-api.com.
Ne lit pas la mémoire du jeu et n'envoie aucune touche.
"""
import ctypes
import json
import os
import queue
import re
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / "reglages.json"
CACHE = HERE / "cache.json"
API = "https://api.deadlock-api.com/v1/"
DEFAULT_BUILD = 658359  # Luentii Gun Holliday
LIVE_TIMEOUT = 60  # le mod répète ses lignes au moins toutes les 20 s

ANTI = {
    "gun": ["Weapon Shielding", "Bullet Resilience", "Metal Skin", "Plated Armor"],
    "spirit": ["Spirit Shielding", "Spirit Resilience", "Counterspell", "Spellbreaker"],
}
LABEL = {"gun": "balles", "spirit": "spirit"}


# ---------- Données ----------

def fetch(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        path.replace(path.with_suffix(".bak"))  # on garde le fichier abîmé
        return default


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def gun_share(popular, items):
    """Part « balles » d'un héros, estimée par l'argent mis en items weapon ou spirit.

    shortcut: les achats ne sont pas les dégâts réels ; à remplacer si une source de dégâts apparaît.
    """
    spent = {"weapon": 0, "spirit": 0}
    for phase in (popular or {}).values():
        for row in phase if isinstance(phase, list) else []:
            item = items.get(row["item_id"])
            if item and item["slot"] in spent:
                spent[item["slot"]] += row["pick_pct"] * item["cost"]
    total = sum(spent.values())
    # Personne ne fait 0 % ou 100 % d'un seul type : on borne.
    return min(0.85, max(0.15, spent["weapon"] / total)) if total else 0.5


def parse_assets(raw_items, raw_heroes):
    upgrades = [i for i in raw_items if i.get("type") == "upgrade"]
    by_class = {i["class_name"]: i["id"] for i in upgrades}
    items = {
        i["id"]: {
            "name": i["name"],
            "cost": i.get("cost") or 0,
            "slot": i.get("item_slot_type"),
            "shop": bool(i.get("shopable")),
            "parts": [by_class[c] for c in i.get("component_items") or [] if c in by_class],
        }
        for i in upgrades
    }
    heroes = {
        h["id"]: {"name": h["name"], "gun": gun_share(h.get("popular_items"), items)}
        for h in raw_heroes
        if h.get("player_selectable") and not h.get("disabled")
    }
    return items, heroes


def load_assets():
    try:
        items, heroes = parse_assets(fetch("assets/items"), fetch("assets/heroes"))
        write_json(CACHE, {"items": items, "heroes": heroes})
        return items, heroes
    except OSError:
        cached = read_json(CACHE, None)
        if not cached:
            raise
        # JSON transforme les clés entières en texte
        return tuple({int(k): v for k, v in cached[n].items()} for n in ("items", "heroes"))


def category_name(name):
    if not name.startswith("#"):
        return name.strip() or "Autres"
    for key, label in (("Early", "Début"), ("Mid", "Milieu"), ("Late", "Fin")):
        if key in name:
            return label
    return "Autres"


def parse_build(raw):
    b = raw["hero_build"]
    categories, seen = [], set()
    for c in b["details"]["mod_categories"]:
        mods = []
        for m in c.get("mods") or []:
            if m["ability_id"] not in seen:
                seen.add(m["ability_id"])
                mods.append({"id": m["ability_id"], "note": (m.get("annotation") or "").strip()})
        if mods:
            categories.append({"name": category_name(c["name"]), "optional": bool(c.get("optional")), "mods": mods})
    if categories and all(c["optional"] for c in categories):
        for c in categories:
            c["optional"] = False
    return {"id": b["hero_build_id"], "hero": b["hero_id"], "name": b["name"].strip(), "categories": categories}


def load_build(build_id):
    rows = fetch(f"builds?build_id={int(build_id)}&only_latest=true")
    if not rows:
        raise ValueError(f"Aucun build public avec l'ID {build_id}.")
    build = parse_build(rows[0])
    if not build["categories"]:
        raise ValueError("Ce build ne contient aucun item.")
    return build


# ---------- Conseils ----------

def covered(owned, items):
    """Items possédés, plus les composants déjà absorbés par leurs améliorations."""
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


def advise(build, enemies, owned, items, heroes, focus="auto"):
    """Renvoie (part balles, [(item_id, raison)]). enemies : [{"hero", "souls"}]."""
    known = [e for e in enemies if e["hero"] in heroes]
    if not known:
        return None, []
    use_souls = all(e.get("souls") for e in known)
    weights = [e["souls"] if use_souls else 1 for e in known]
    gun = sum(w * heroes[e["hero"]]["gun"] for w, e in zip(weights, known)) / sum(weights)
    if focus in LABEL:
        shares = {k: float(k == focus) for k in LABEL}
    else:
        shares = {"gun": gun, "spirit": 1 - gun}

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
        why = f"contre les dégâts {LABEL[kind]}, surtout {heroes[threat['hero']]['name']}"
        if use_souls:
            why += f" ({threat['souls'] / 1000:.1f}k souls)"
        for i in ids[: 1 if out else 2]:
            out.append((i, why + ("" if i in in_build else " (hors build)")))
    return gun, out


# ---------- Lecture du journal ----------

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
    """Suit les lignes [DMM-LIVE] que le mod de Deadlock Mod Manager écrit dans console.log."""

    TAG = "[DMM-LIVE] "

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.sides, self.clock, self.last_seen, self.partial = {}, None, None, b""
        # On part de la fin : les anciennes parties ne comptent pas, le mod se répète de toute façon.
        self.offset = self._size() or 0

    def _size(self):
        try:
            return self.path.stat().st_size if self.path else None
        except OSError:
            return None

    def poll(self, now=None):
        size = self._size()
        if size is None:
            return
        if size < self.offset:  # le jeu a recréé son journal
            self.offset, self.partial = 0, b""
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

    def _line(self, line, now):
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
                self.sides = {}  # nouvelle partie
            self.clock = clock
        self.sides[msg.get("side")] = msg.get("players") or []
        self.last_seen = now

    def state(self, now=None):
        """{"me", "enemies", "clock"} si une partie est en cours et que ton équipe est identifiée."""
        now = time.monotonic() if now is None else now
        if self.last_seen is None or now - self.last_seen > LIVE_TIMEOUT:
            return None
        # « friendly » est un emplacement fixe du jeu, pas ton équipe : on cherche le joueur local.
        mine = next((s for s, ps in self.sides.items() if any(p.get("me") for p in ps)), None)
        if mine is None:
            return None
        me = next(p for p in self.sides[mine] if p.get("me"))
        enemies = [
            {"hero": p["hid"], "souls": parse_souls(p.get("s"))}
            for s, ps in self.sides.items() if s != mine
            for p in ps if p.get("hid")
        ]
        return {"me": me.get("hid"), "enemies": enemies, "clock": self.clock}


def find_log():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            steam = Path(winreg.QueryValueEx(k, "SteamPath")[0])
        vdf = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for p in re.findall(r'"path"\s+"([^"]+)"', vdf):
        game = Path(p.replace("\\\\", "\\")) / "steamapps/common/Deadlock/game/citadel"
        if game.is_dir():
            return game / "console.log"
    return None


# ---------- Fenêtre ----------

BG, CARD, RAISED, FG, DIM, ACCENT = "#15171c", "#20242c", "#363d4a", "#ece7dc", "#969ba6", "#e0a84f"
SLOT = {"weapon": "#e39a4b", "vitality": "#7fc95f", "spirit": "#b78af0"}
FOCUS = {"auto": "Auto", "gun": "Balles", "spirit": "Spirit"}


class App:
    def __init__(self, tk, ttk):
        self.tk, self.ttk = tk, ttk
        s = read_json(SETTINGS, {})
        self.builds = {int(k): v for k, v in s.get("builds", {}).items()}
        self.current = s.get("current")
        self.enemies = s.get("enemies", [])
        self.owned = set(s.get("owned", []))
        self.clock = s.get("clock")
        self.focus = s.get("focus", "auto")
        self.items, self.heroes = {}, {}
        self.show_options = self.folded = False
        self.status, self.drawn, self.dialog = "Chargement…", None, None
        self.last_hero = None
        self.jobs = queue.Queue()
        self.log = LiveLog(find_log())

        self.root = root = tk.Tk()
        root.title("Deadlock Helper")
        self.px = root.winfo_fpixels("1i") / 96
        root.overrideredirect(True)
        root.attributes("-topmost", True, "-alpha", 0.97)
        root.configure(bg=BG)
        x, y = s.get("pos", [40, 160])
        x = min(max(0, x), root.winfo_screenwidth() - 100)
        y = min(max(0, y), root.winfo_screenheight() - 60)
        root.geometry(f"+{x}+{y}")
        self.frame = tk.Frame(root, bg=BG, padx=10, pady=8)
        self.frame.pack()
        root.update_idletasks()
        self.no_activate()
        self.run(self.load_all)
        self.tick()

    def no_activate(self):
        """Un clic sur l'overlay ne prend pas le clavier au jeu."""
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        hwnd = ctypes.c_void_p(user32.GetParent(self.root.winfo_id()) or self.root.winfo_id())
        style = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)  # NOACTIVATE | TOOLWINDOW

    # -- tâches réseau, hors du fil de l'interface

    def run(self, work, *args):
        def target():
            try:
                self.jobs.put(work(*args))
            except Exception as e:
                message = str(e) if isinstance(e, ValueError) else f"Réseau indisponible ({type(e).__name__})."
                self.jobs.put(lambda: self.set_status(message))
        threading.Thread(target=target, daemon=True).start()

    def load_all(self):
        items, heroes = load_assets()
        fresh, failed = {}, 0
        for bid in list(self.builds) or [DEFAULT_BUILD]:
            try:
                fresh[bid] = load_build(bid)
            except (OSError, ValueError):
                failed += 1

        def apply():
            self.items, self.heroes = items, heroes
            self.builds.update(fresh)
            if self.current not in self.builds:
                self.current = next(iter(self.builds), None)
            self.set_status("Build non actualisé : copie locale utilisée." if failed else "")
            self.save()
        return apply

    def add_build(self, text):
        m = re.fullmatch(r"\s*(\d{1,10})\s*", text)
        if not m:
            return self.set_status("L'ID d'un build est un nombre, par exemple 658359.")
        self.set_status("Chargement du build…")

        def work():
            build = load_build(m[1])

            def apply():
                self.builds[build["id"]] = build
                self.select(build["id"])
                self.set_status(f"Ajouté : {build['name']}")
                self.fill_dialog()
            return apply
        self.run(work)

    # -- état

    def set_status(self, text):
        self.status = text

    def save(self):
        write_json(SETTINGS, {
            "builds": self.builds, "current": self.current, "enemies": self.enemies,
            "owned": sorted(self.owned), "clock": self.clock, "focus": self.focus,
            "pos": [self.root.winfo_x(), self.root.winfo_y()],
        })

    def select(self, build_id):
        if build_id != self.current:
            self.current, self.owned = build_id, set()
            self.save()

    def toggle(self, item_id):
        self.owned ^= {item_id}
        self.save()

    def new_game(self):
        self.owned = set()
        self.save()

    def tick(self):
        while not self.jobs.empty():
            self.jobs.get()()
        self.log.poll()
        live = self.log.state()
        if live:
            if live["clock"] is not None:
                if self.clock is not None and live["clock"] < self.clock - 30:
                    self.owned = set()
                self.clock = live["clock"]
            if live["me"] and live["me"] != self.last_hero:
                self.last_hero = live["me"]
                build = self.builds.get(self.current)
                if build and build["hero"] != live["me"]:
                    match = next((i for i, b in self.builds.items() if b["hero"] == live["me"]), None)
                    if match:
                        self.select(match)
        self.draw(live)
        self.root.after(500, self.tick)

    # -- dessin

    def draw(self, live):
        enemies = live["enemies"] if live and live["enemies"] else [{"hero": h, "souls": None} for h in self.enemies]
        key = repr((live and live["me"], bool(live), enemies, self.current, sorted(self.owned), self.focus,
                    self.show_options, self.folded, self.status, len(self.items),
                    self.builds.get(self.current)))
        if key == self.drawn:
            return
        self.drawn = key
        for w in self.frame.winfo_children():
            w.destroy()
        tk, f = self.tk, self.frame
        wrap = int(300 * self.px)

        def text(parent, value, color=FG, size=9, bold=False, **pack):
            label = tk.Label(parent, text=value, fg=color, bg=parent["bg"], justify="left", anchor="w",
                             wraplength=wrap, font=("Segoe UI", size, "bold" if bold else "normal"))
            label.pack(**{"anchor": "w", "fill": "x", **pack})
            return label

        def button(parent, value, command, side="right"):
            tk.Button(parent, text=value, command=command, bg=RAISED, fg=FG, activebackground=ACCENT, relief="flat",
                      bd=0, padx=7, pady=2, takefocus=0, font=("Segoe UI", 9)).pack(side=side, padx=(4, 0))

        bar = tk.Frame(f, bg=BG, width=wrap)
        bar.pack(fill="x")
        button(bar, "✕", self.quit)
        button(bar, "▾" if self.folded else "▴", self.fold)
        button(bar, "Réglages", self.open_dialog)
        title = text(bar, "Deadlock Helper", ACCENT, 10, True, side="left")
        for w in (bar, title):
            w.bind("<ButtonPress-1>", self.grab)
            w.bind("<B1-Motion>", self.drag)
            w.bind("<ButtonRelease-1>", lambda e: self.save())
        tk.Frame(f, bg=BG, width=wrap, height=1).pack()

        if self.status:
            text(f, self.status, DIM)
        build = self.builds.get(self.current)
        if not build or not self.items:
            return

        found = next_item(build, self.owned, self.items)
        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        if found:
            mod, phase = found
            item = self.items[mod["id"]]
            text(card, f"PROCHAIN ITEM · {phase}", DIM, 8)
            text(card, item["name"], SLOT.get(item["slot"], FG), 13, True)
            text(card, f"Reste {remaining_cost(mod['id'], self.owned, self.items)} souls à payer")
            if mod["note"]:
                text(card, mod["note"][:180], DIM)
            button(card, "Acheté", lambda: self.toggle(mod["id"]), side="left")
        else:
            text(card, "Build principal terminé", ACCENT, 11, True)
        if self.folded:
            return

        gun, tips = advise(build, enemies, self.owned, self.items, self.heroes, self.focus)
        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        text(card, "DÉFENSE CONSEILLÉE", DIM, 8)
        if gun is None:
            text(card, "Choisis les ennemis dans Réglages, ou lance une partie avec le mod Live.")
        else:
            text(card, f"Ennemis : environ {gun:.0%} balles, {1 - gun:.0%} spirit (estimation)".replace("%", " %"), DIM)
            for item_id, why in tips:
                row = tk.Frame(card, bg=CARD)
                row.pack(fill="x", pady=(3, 0))
                button(row, "Acheté", lambda i=item_id: self.toggle(i))
                text(row, f"{self.items[item_id]['name']} · {self.items[item_id]['cost']}", SLOT["vitality"], 10, True)
                text(card, why, DIM, 8)
            if not tips:
                text(card, "Tous les items conseillés sont achetés.")
            row = tk.Frame(card, bg=CARD)
            row.pack(fill="x", pady=(5, 0))
            text(row, "Je subis surtout :", DIM, side="left", fill="none")
            for k, label in FOCUS.items():
                tk.Button(row, text=label, command=lambda k=k: self.set_focus(k), relief="flat", bd=0, padx=6,
                          bg=ACCENT if k == self.focus else BG, fg=BG if k == self.focus else FG,
                          takefocus=0, font=("Segoe UI", 8)).pack(side="left", padx=2)

        hero = self.heroes.get(build["hero"], {}).get("name", "?")
        text(f, f"{hero} · {build['name']}", ACCENT, 9, True, pady=(6, 0))
        if live and live["me"] and live["me"] != build["hero"]:
            text(f, f"Tu joues {self.heroes.get(live['me'], {}).get('name', '?')} : ajoute un build pour ce héros.", DIM)
        done = covered(self.owned, self.items)
        for c in build["categories"]:
            if c["optional"] and not self.show_options:
                continue
            text(f, c["name"], DIM, 8, pady=(3, 0))
            grid = tk.Frame(f, bg=BG)
            grid.pack(fill="x")
            grid.columnconfigure((0, 1), weight=1, uniform="c")
            for n, m in enumerate(m for m in c["mods"] if m["id"] in self.items):
                item, has = self.items[m["id"]], m["id"] in done
                tk.Button(grid, text=("✓ " if has else "○ ") + item["name"], anchor="w", relief="flat", bd=0, bg=BG,
                          fg=DIM if has else SLOT.get(item["slot"], FG), activebackground=CARD, activeforeground=FG,
                          takefocus=0, pady=0, font=("Segoe UI", 9),
                          command=lambda i=m["id"]: self.toggle(i)).grid(row=n // 2, column=n % 2, sticky="ew")
        row = tk.Frame(f, bg=BG)
        row.pack(fill="x", pady=(6, 0))
        button(row, "Masquer les options" if self.show_options else "Voir les options", self.flip_options, "left")
        button(row, "Nouvelle partie", self.new_game, "left")
        text(f, "● Partie détectée" if live else "○ Pas de partie détectée : mode manuel",
             SLOT["vitality"] if live else DIM, 8, pady=(4, 0))

    def set_focus(self, k):
        self.focus = k
        self.save()

    def flip_options(self):
        self.show_options = not self.show_options

    def fold(self):
        self.folded = not self.folded

    def grab(self, e):
        self.origin = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def drag(self, e):
        self.root.geometry(f"+{e.x_root - self.origin[0]}+{e.y_root - self.origin[1]}")

    def quit(self):
        self.save()
        self.root.destroy()

    # -- réglages : fenêtre normale, car il faut le clavier

    def open_dialog(self):
        if self.dialog and self.dialog.winfo_exists():
            return self.dialog.lift()
        self.dialog = self.tk.Toplevel(self.root, padx=14, pady=12)
        self.dialog.title("Deadlock Helper : réglages")
        self.dialog.attributes("-topmost", True)
        self.dialog.resizable(False, False)
        self.fill_dialog()

    def fill_dialog(self):
        d, tk, ttk = self.dialog, self.tk, self.ttk
        if not d or not d.winfo_exists():
            return
        for w in d.winfo_children():
            w.destroy()
        ttk.Label(d, text="Build utilisé").grid(row=0, column=0, columnspan=2, sticky="w")
        ids = list(self.builds)
        names = [f"{self.heroes.get(self.builds[i]['hero'], {}).get('name', '?')} · {self.builds[i]['name']} ({i})" for i in ids]
        box = ttk.Combobox(d, values=names, state="readonly", width=52)
        if self.current in ids:
            box.current(ids.index(self.current))
        box.bind("<<ComboboxSelected>>", lambda e: self.select(ids[box.current()]))
        box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))

        ttk.Label(d, text="Ajouter un build par son ID (visible dans le jeu)").grid(row=2, column=0, columnspan=2, sticky="w")
        entry = ttk.Entry(d)
        entry.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        entry.bind("<Return>", lambda e: self.add_build(entry.get()))
        ttk.Button(d, text="Ajouter", command=lambda: self.add_build(entry.get())).grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=(2, 8))

        ttk.Label(d, text="Ennemis (utilisés si la partie n'est pas détectée)").grid(row=4, column=0, columnspan=2, sticky="w")
        heroes = sorted(self.heroes, key=lambda h: self.heroes[h]["name"])
        choices = ["Aucun"] + [self.heroes[h]["name"] for h in heroes]
        boxes = []

        def changed(_):
            self.enemies = [heroes[b.current() - 1] for b in boxes if b.current() > 0]
            self.save()
        for n in range(6):
            b = ttk.Combobox(d, values=choices, state="readonly")
            hero = self.enemies[n] if n < len(self.enemies) else None
            b.current(heroes.index(hero) + 1 if hero in heroes else 0)
            b.bind("<<ComboboxSelected>>", changed)
            b.grid(row=5 + n // 2, column=n % 2, sticky="ew", padx=(0 if n % 2 == 0 else 6, 0), pady=2)
            boxes.append(b)


def main():
    import tkinter as tk
    from tkinter import ttk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # texte net si Windows est zoomé
    except OSError:
        pass
    App(tk, ttk).root.mainloop()


if __name__ == "__main__":
    main()
