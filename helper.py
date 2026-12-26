"""Deadlock Helper: follows a build and suggests defensive items in an always-on-top window.

Only reads console.log and the last builds used (both written by the game), and the public deadlock-api.com API.
Keeps item images in the images folder, and your matches, without player names, in the matches folder.
Does not read game memory and sends no key presses.
"""
import ctypes
import os
import queue
import re
import threading
import time
from ctypes import wintypes
from http.client import HTTPException

import purchase_mod
from advice import advise, covered, main_items, remaining_cost, stage
from data import HERE, IMAGES, load_assets, load_build, load_images, load_matchups, read_json, write_json
from live import LiveLog, Purchases, Recorder, find_log, last_used_builds

SETTINGS = HERE / "settings.json"
MATCHES = HERE / "matches"
DEFAULT_BUILD = 658359  # Luentii Gun Holliday

BG, CARD, RAISED, FG, DIM, ACCENT = "#15171c", "#20242c", "#363d4a", "#ece7dc", "#969ba6", "#e0a84f"
SLOT = {"weapon": "#e39a4b", "vitality": "#7fc95f", "spirit": "#b78af0"}
# Windows key codes. Without F7 (Deadlock console) or F12 (reserved by Windows).
KEYS = {"None": None, "F6": 0x75, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "Insert": 0x2D, "End": 0x23}


class Hotkey:
    """A global key registered with Windows: other keys are never read."""

    def __init__(self, on_press):
        self.on_press, self.thread = on_press, None

    def set(self, code):
        """Replaces the key. Returns False if another application already uses it."""
        if self.thread:
            ctypes.windll.user32.PostThreadMessageW(self.thread.native_id, 0x0012, 0, 0)  # WM_QUIT
            self.thread.join()
            self.thread = None
        if code is None:
            return True
        ready, result = threading.Event(), []

        def loop():
            user32, msg = ctypes.windll.user32, wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the message queue
            result.append(bool(user32.RegisterHotKey(None, 1, 0x4000, code)))  # MOD_NOREPEAT
            ready.set()
            if result[0]:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == 0x0312:  # WM_HOTKEY
                        self.on_press()
                user32.UnregisterHotKey(None, 1)
        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        ready.wait()
        if result[0]:
            self.thread = thread
        return result[0]


class App:
    def __init__(self, tk, ttk):
        self.tk, self.ttk = tk, ttk
        s = read_json(SETTINGS, {})
        self.builds = {int(k): v for k, v in s.get("builds", {}).items()}
        self.current = s.get("current")
        self.enemies = s.get("enemies", [])
        self.owned = set(s.get("owned", []))
        self.clock = s.get("clock")
        self.key = s.get("key", "F8")
        self.items, self.heroes = {}, {}
        self.matchups, self.asked = {}, set()  # hero, or None for all heroes -> data.matchups()
        self.icons, self.images_ready = {}, False
        self.show_options = self.folded = False
        self.status, self.drawn, self.dialog = "Loading…", None, None
        self.last_hero = self.shown = None  # shown: the item suggested first
        self.game_build, self.next_check = None, 0  # (hero, ID) last seen in the game's file
        self.jobs = queue.Queue()
        self.log = LiveLog(find_log())
        self.purchases, self.bag, self.mod_outdated = Purchases(), None, False
        self.recorder = Recorder(MATCHES)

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
        self.visible = True
        self.hotkey = Hotkey(lambda: self.jobs.put(self.flip_visible))
        self.key_error = not self.hotkey.set(KEYS.get(self.key))
        self.run(self.load_all)
        self.tick()

    def no_activate(self):
        """Clicking the overlay does not take the keyboard away from the game."""
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        self.hwnd = hwnd = ctypes.c_void_p(user32.GetParent(self.root.winfo_id()) or self.root.winfo_id())
        style = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)  # NOACTIVATE | TOOLWINDOW

    def flip_visible(self):
        self.visible = not self.visible
        # ShowWindow rather than deiconify: showing again must not take the keyboard away from the game.
        ctypes.windll.user32.ShowWindow(self.hwnd, 4 if self.visible else 0)  # SHOWNOACTIVATE / HIDE

    def set_key(self, name):
        self.key = name
        self.key_error = not self.hotkey.set(KEYS[name])
        self.save()

    # -- network jobs, off the UI thread

    def run(self, work, *args):
        def target():
            try:
                self.jobs.put(work(*args))
            except Exception as e:
                message = str(e) if isinstance(e, ValueError) else f"Network unavailable ({type(e).__name__})."
                self.jobs.put(lambda: self.set_status(message))
        threading.Thread(target=target, daemon=True).start()

    def load_all(self):
        items, heroes = load_assets()
        mod_outdated = bool(self.log.path) and purchase_mod.outdated(self.log.path.parent)
        fresh, failed = {}, 0
        for bid in list(self.builds) or [DEFAULT_BUILD]:
            try:
                fresh[bid] = load_build(bid)
            except (OSError, ValueError):
                failed += 1

        def apply():
            self.items, self.heroes, self.mod_outdated = items, heroes, mod_outdated
            self.builds.update(fresh)
            if self.current not in self.builds:
                self.current = next(iter(self.builds), None)
            self.set_status("Build not refreshed: using the local copy." if failed else "")
            self.save()
            self.run(self.load_icons, items)
        return apply

    def load_matchups(self, hero):
        found = load_matchups(self.items, hero)

        def apply():
            self.matchups[hero] = found
        return apply

    def load_icons(self, items):
        load_images(items)

        def apply():
            self.images_ready = True
        return apply

    def icon(self, item_id, size):
        """Scaled-down item image, or "" if it is missing: Tk then shows only the text."""
        if (item_id, size) not in self.icons:
            try:
                full = self.tk.PhotoImage(master=self.root, file=IMAGES / f"{item_id}.png")
            except self.tk.TclError:
                return ""
            self.icons[item_id, size] = full.subsample(max(1, round(full.width() / (size * self.px))))
        return self.icons[item_id, size]

    def add_build(self, text):
        m = re.fullmatch(r"\s*(\d{1,10})\s*", text)
        if not m:
            return self.set_status("A build ID is a number, for example 658359.")
        self.set_status("Loading build…")

        def work():
            build = load_build(m[1])

            def apply():
                self.builds[build["id"]] = build
                self.select(build["id"])
                self.set_status(f"Added: {build['name']}")
                self.fill_dialog()
            return apply
        self.run(work)

    # -- state

    def set_status(self, text):
        self.status = text

    def save(self):
        write_json(SETTINGS, {
            "builds": self.builds, "current": self.current, "enemies": self.enemies,
            "owned": sorted(self.owned), "clock": self.clock, "key": self.key,
            "pos": [self.root.winfo_x(), self.root.winfo_y()],
        })

    def select(self, build_id):
        self.set_status("")
        if build_id != self.current:
            self.current = build_id
            self.new_game()

    def follow_game(self, hero, now):
        """Uses the build chosen in the game. Acts only when it changes, so a build picked by hand stays."""
        if now < self.next_check or hero not in self.heroes:
            return
        self.next_check = now + 5
        build_id = last_used_builds().get(self.heroes[hero].get("class"))
        if not build_id or (hero, build_id) == self.game_build:
            return
        self.game_build = wanted = hero, build_id
        if build_id in self.builds:
            return self.use_game_build(self.builds[build_id], hero)

        def work():
            build = None
            try:
                build = load_build(build_id)
            except ValueError:
                pass  # not public
            except (OSError, HTTPException):
                def retry():
                    if self.game_build == wanted:
                        self.game_build, self.next_check = None, time.monotonic() + 30
                        self.set_status("Network unavailable: the game's build will be retried.")
                return retry

            def apply():
                if self.game_build == wanted:  # otherwise the game has moved on to another build
                    self.use_game_build(build, hero)
            return apply
        self.run(work)

    def use_game_build(self, build, hero):
        # The game's default builds have IDs that belong to other heroes in the API.
        if not build or build["hero"] != hero:
            return self.set_status("The game's build is not available online: the overlay keeps its own.")
        old = self.builds.get(self.current)
        self.builds[build["id"]] = build
        if old and old["hero"] == hero:
            self.current = build["id"]  # same match: keep the ticked items
            self.save()
        else:
            self.select(build["id"])
        self.set_status("")
        self.fill_dialog()

    def toggle(self, item_id):
        self.owned ^= {item_id}
        self.save()

    def new_game(self):
        self.owned, self.purchases = set(), Purchases()  # what you are carrying will be ticked again
        self.log.forget_damage()
        self.save()

    def make_mod(self):
        if not self.log.path:
            return self.set_status("Deadlock was not found on this PC.")
        self.set_status("Creating the mod…")

        def work():
            out = purchase_mod.build(self.log.path.parent)

            def apply():
                self.mod_outdated = False
                self.set_status(f"{out.name} is ready: add it with 'Add Local Mod' in Deadlock Mod Manager.")
                os.startfile(out.parent)
            return apply
        self.run(work)

    def tick(self):
        while not self.jobs.empty():
            self.jobs.get()()
        self.log.poll()
        live = self.log.state(heroes=self.heroes)
        if live:
            if live["clock"] is not None:
                if self.clock is not None and live["clock"] < self.clock - 30:
                    self.new_game()
                self.clock = live["clock"]
            hero = live["me"]["hero"]
            if hero and hero != self.last_hero:
                self.last_hero = hero
                build = self.builds.get(self.current)
                if build and build["hero"] != hero:
                    match = next((i for i, b in self.builds.items() if b["hero"] == hero), None)
                    if match:
                        self.select(match)
            self.follow_game(hero, time.monotonic())
        self.bag = self.log.bag()
        if self.items:
            bought, fresh_game = self.purchases.update(self.bag, self.items, time.monotonic())
            if fresh_game:
                self.new_game()
            elif bought - self.owned:
                self.owned |= bought
                self.save()
            for hero in (self.builds.get(self.current, {}).get("hero"), None):
                if hero not in self.asked:
                    self.asked.add(hero)
                    self.run(self.load_matchups, hero)
        if live:
            taken = self.log.taken()
            self.recorder.add({**live, "build": self.current, "owned": sorted(self.owned),
                               "purchases_read": self.bag is not None, "taken": taken if taken[1] else None}, time.monotonic())
        self.draw(live)
        self.root.after(100, self.tick)  # short enough for the key to respond quickly

    # -- drawing

    def draw(self, live):
        # Only what is shown: a kill must not redraw the window.
        enemies = ([{"hero": e["hero"], "souls": e["souls"]} for e in live["enemies"]] if live and live["enemies"]
                   else [{"hero": h, "souls": None} for h in self.enemies])
        me = live and live["me"]["hero"]
        now = stage(live)
        taken = self.log.taken()
        share = f"{taken[0] / taken[1]:.0%} bullet, {1 - taken[0] / taken[1]:.0%} spirit" if taken[1] else ""
        key = repr((me, bool(live), enemies, now and int(now), self.current, sorted(self.owned), share, taken[1] // 500,
                    self.show_options, self.folded, self.status, self.key, self.key_error, len(self.items),
                    self.bag is None, self.log.unread + self.purchases.unknown, self.mod_outdated,
                    self.builds.get(self.current), self.images_ready,
                    [hero for hero, found in self.matchups.items() if found]))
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
        button(bar, "Settings", self.open_dialog)
        title = text(bar, "Deadlock Helper", ACCENT, 10, True, side="left")
        for w in (bar, title):
            w.bind("<ButtonPress-1>", self.grab)
            w.bind("<B1-Motion>", self.drag)
            w.bind("<ButtonRelease-1>", lambda e: self.save())
        tk.Frame(f, bg=BG, width=wrap, height=1).pack()

        if self.key_error:
            text(f, f"The {self.key} key is already taken: choose another one in Settings.", ACCENT)
        if self.mod_outdated:
            text(f, "Deadlock changed its interface: disable the purchase detection mod in Deadlock Mod Manager.", ACCENT)
        if self.status:
            text(f, self.status, DIM)
        build = self.builds.get(self.current)
        if not build or not self.items:
            return

        gun, tips = advise(build, enemies, self.owned, self.items, self.heroes, taken,
                           self.matchups.get(build["hero"]), self.matchups.get(None), now, self.shown)
        self.shown = tips[0][0] if tips else None
        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        if not main_items(build, self.owned, self.items):
            text(card, "Main build complete", ACCENT, 11, True)
        if tips:
            best, why = tips[0]
            item = self.items[best]
            text(card, "BUY NEXT", DIM, 8)
            text(card, f" {item['name']}", SLOT.get(item["slot"], FG), 13, True).configure(
                image=self.icon(best, 48), compound="left")
            text(card, f"{remaining_cost(best, self.owned, self.items)} souls left to pay")
            text(card, why, DIM, 8)
            note = next((m["note"] for c in build["categories"] for m in c["mods"] if m["id"] == best), "")
            if note:
                text(card, note[:180], DIM)
            button(card, "Bought", lambda: self.toggle(best), side="left")
        if self.folded:
            return

        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        text(card, "THEN", DIM, 8)
        if gun is None:
            text(card, "Choose the enemies in Settings, or start a match with the Live mod.")
        else:
            ranked = sorted((e for e in enemies if e["hero"] in self.heroes), key=lambda e: -(e["souls"] or 0))
            text(card, " · ".join(self.heroes[e["hero"]]["name"] + (f" {e['souls'] / 1000:.1f}k" if e["souls"] else "")
                                  for e in ranked))
            text(card, f"You took: {share} (measured)" if share else "You took: not read yet, using the estimate", DIM)
            text(card, f"Enemy team: about {gun:.0%} bullet, {1 - gun:.0%} spirit (estimate)", DIM)
            if not (self.matchups.get(build["hero"]) and self.matchups.get(None)):
                text(card, "Match statistics incomplete (loading or offline): partial advice.", DIM)
            for item_id, why in tips[1:]:
                row = tk.Frame(card, bg=CARD)
                row.pack(fill="x", pady=(3, 0))
                button(row, "Bought", lambda i=item_id: self.toggle(i))
                text(row, f" {self.items[item_id]['name']} · {remaining_cost(item_id, self.owned, self.items)}",
                     SLOT.get(self.items[item_id]["slot"], FG), 10, True
                     ).configure(image=self.icon(item_id, 28), compound="left")
                text(card, why, DIM, 8)
            if not tips[1:]:
                text(card, "Nothing else stands out: follow your build.")

        hero = self.heroes.get(build["hero"], {}).get("name", "?")
        text(f, f"{hero} · {build['name']}", ACCENT, 9, True, pady=(6, 0))
        if me and me != build["hero"]:
            text(f, f"You are playing {self.heroes.get(me, {}).get('name', '?')}: add a build for this hero.", DIM)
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
                tk.Button(grid, text=(" ✓ " if has else " ○ ") + item["name"], anchor="w",
                          image=self.icon(m["id"], 22), compound="left", relief="flat", bd=0, bg=BG,
                          fg=DIM if has else SLOT.get(item["slot"], FG), activebackground=CARD, activeforeground=FG,
                          takefocus=0, pady=0, font=("Segoe UI", 9),
                          command=lambda i=m["id"]: self.toggle(i)).grid(row=n // 2, column=n % 2, sticky="ew")
        row = tk.Frame(f, bg=BG)
        row.pack(fill="x", pady=(6, 0))
        button(row, "Hide options" if self.show_options else "Show options", self.flip_options, "left")
        button(row, "New match", self.new_game, "left")
        text(f, "● Match detected" if live else "○ No match detected: manual mode",
             SLOT["vitality"] if live else DIM, 8, pady=(4, 0))
        if self.bag is None:
            text(f, "○ Purchases not detected: tick them by hand", DIM, 8)
        elif missed := self.log.unread + self.purchases.unknown:
            text(f, f"● Purchases detected, except {missed} not recognized: tick by hand", ACCENT, 8)
        else:
            text(f, "● Purchases detected", SLOT["vitality"], 8)
        if KEYS.get(self.key) and not self.key_error:
            text(f, f"{self.key}: show or hide", DIM, 8)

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

    # -- settings: a normal window, because the keyboard is needed

    def open_dialog(self):
        if self.dialog and self.dialog.winfo_exists():
            return self.dialog.lift()
        self.dialog = self.tk.Toplevel(self.root, padx=14, pady=12)
        self.dialog.title("Deadlock Helper: settings")
        self.dialog.attributes("-topmost", True)
        self.dialog.resizable(False, False)
        self.fill_dialog()

    def fill_dialog(self):
        d, tk, ttk = self.dialog, self.tk, self.ttk
        if not d or not d.winfo_exists():
            return
        for w in d.winfo_children():
            w.destroy()
        ttk.Label(d, text="Build in use").grid(row=0, column=0, columnspan=2, sticky="w")
        ids = list(self.builds)
        names = [f"{self.heroes.get(self.builds[i]['hero'], {}).get('name', '?')} · {self.builds[i]['name']} ({i})" for i in ids]
        box = ttk.Combobox(d, values=names, state="readonly", width=52)
        if self.current in ids:
            box.current(ids.index(self.current))
        box.bind("<<ComboboxSelected>>", lambda e: self.select(ids[box.current()]))
        box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))

        ttk.Label(d, text="Add a build by its ID (shown in the game)").grid(row=2, column=0, columnspan=2, sticky="w")
        entry = ttk.Entry(d)
        entry.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        entry.bind("<Return>", lambda e: self.add_build(entry.get()))
        ttk.Button(d, text="Add", command=lambda: self.add_build(entry.get())).grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=(2, 8))

        ttk.Label(d, text="Enemies (used if the match is not detected)").grid(row=4, column=0, columnspan=2, sticky="w")
        heroes = sorted(self.heroes, key=lambda h: self.heroes[h]["name"])
        choices = ["None"] + [self.heroes[h]["name"] for h in heroes]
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

        ttk.Label(d, text="Key to show or hide the overlay").grid(row=8, column=0, sticky="w", pady=(8, 0))
        keys = ttk.Combobox(d, values=list(KEYS), state="readonly")
        keys.set(self.key)
        keys.bind("<<ComboboxSelected>>", lambda e: self.set_key(keys.get()))
        keys.grid(row=8, column=1, sticky="ew", padx=(6, 0), pady=(8, 0))

        ttk.Label(d, text="Purchase detection (mod to add once)").grid(row=9, column=0, sticky="w", pady=(8, 0))
        ttk.Button(d, text="Create the mod", command=self.make_mod).grid(row=9, column=1, sticky="ew", padx=(6, 0), pady=(8, 0))


def main():
    import tkinter as tk
    from tkinter import ttk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text if Windows is scaled
    except OSError:
        pass
    App(tk, ttk).root.mainloop()


if __name__ == "__main__":
    main()
