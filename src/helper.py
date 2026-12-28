"""Deadlock Helper: follows a build and suggests items in an always-on-top window, and what to do on the map in another.

Only reads console.log and the last builds used (both written by the game), and the public deadlock-api.com API.
Keeps item images in local/images, and your matches, without player names, in local/matches.
Does not read game memory and sends no key presses.
"""
import ctypes
import functools
import html
import logging
import queue
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from logging.handlers import RotatingFileHandler

import purchase_mod
import update
from advice import (advise, answered, covered, is_late, lane_tips, main_items, next_move, rank_draft, remaining_cost, stage, survive,
                    to_sell)
from data import (HERE, IMAGES, LANE_MINUTES, LOCAL, load_assets, load_build, load_images, load_lane, load_matchups, read_json,
                  write_json)
from live import LiveLog, Purchases, Recorder, find_log, game_language, last_used_builds, recognized

SETTINGS = LOCAL / "settings.json"
MATCHES = LOCAL / "matches"
DEFAULT_BUILD = 658359  # Luentii Gun Holliday

BG, CARD, RAISED, FG, DIM, ACCENT = "#15171c", "#20242c", "#363d4a", "#ece7dc", "#969ba6", "#e0a84f"
SLOT = {"weapon": "#e39a4b", "vitality": "#7fc95f", "spirit": "#b78af0"}
# Windows key codes of the names that older settings saved without a code.
KEYS = {"None": None, "F6": 0x75, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "Insert": 0x2D, "End": 0x23}
# (zoom, build beside the advice?), tried in this order until the overlay fits: smaller text would be hard to read in one column.
LAYOUTS = [(1, False), (.9, False), (.8, False), (.7, False), (1, True), (.9, True), (.8, True), (.7, True), (.6, True), (.5, True), (.4, True),
           (.3, True), (.25, True)]
MODIFIERS = {0x10, 0x11, 0x12, 0x5B, 0x5C}  # Shift, Ctrl, Alt, Windows: not usable alone


def game_active():
    """Whether Deadlock is the window in use. Asks Windows only for the name of the program."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    pid, name, size = wintypes.DWORD(), ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return False
    kernel32.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size))
    kernel32.CloseHandle(process)
    return name.value.lower().endswith("\\deadlock.exe")


class CursorInfo(ctypes.Structure):
    """CURSORINFO"""
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD), ("cursor", wintypes.HANDLE), ("pos", wintypes.POINT)]


def cursor_shown():
    """Whether the mouse pointer is visible: the game hides it while you aim and shows it in the shop and menus."""
    info = CursorInfo(size=ctypes.sizeof(CursorInfo))
    found = ctypes.windll.user32.GetCursorInfo(ctypes.byref(info))
    # A game can also hide the pointer by setting no cursor, which leaves the flag on.
    return bool(found and info.flags & 1 and info.cursor)  # CURSOR_SHOWING


class MonitorInfo(ctypes.Structure):
    """MONITORINFO"""
    _fields_ = [("size", wintypes.DWORD), ("screen", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def work_area(x, y):
    """(left, top, right, bottom) of the screen nearest to a window placed there, without the taskbar."""
    user32, info = ctypes.windll.user32, MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    screen = user32.MonitorFromPoint(wintypes.POINT(x + 50, y + 20), 2)  # MONITOR_DEFAULTTONEAREST
    user32.GetMonitorInfoW(ctypes.c_void_p(screen), ctypes.byref(info))
    return info.work.left, info.work.top, info.work.right, info.work.bottom


def inside(x, y, width, height, area):
    """The position nearest to x, y where the window does not leave the area. Its top left corner, with the title, comes first."""
    left, top, right, bottom = area
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


def aside(spot, other, area):
    """The position of a window (x, y, width, height) next to the other one if it would cover it."""
    x, y, width, height = spot
    left, top, wide, high = other
    if x >= left + wide or left >= x + width or y >= top + high or top >= y + height:
        return x, y
    if left + wide + width <= area[2]:
        return left + wide, y
    return (left - width if left - width >= area[0] else area[2] - width), y  # no room on either side: cover it rather than leave the screen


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


class NotifyIcon(ctypes.Structure):
    """NOTIFYICONDATAW: Windows rejects the icon if the size of the structure is wrong."""
    _fields_ = [("size", wintypes.DWORD), ("hwnd", wintypes.HWND), ("id", wintypes.UINT), ("flags", wintypes.UINT),
                ("message", wintypes.UINT), ("icon", wintypes.HICON), ("tip", wintypes.WCHAR * 128),
                ("state", wintypes.DWORD), ("state_mask", wintypes.DWORD), ("info", wintypes.WCHAR * 256),
                ("version", wintypes.UINT), ("info_title", wintypes.WCHAR * 64), ("info_flags", wintypes.DWORD),
                ("guid", ctypes.c_byte * 16), ("balloon_icon", wintypes.HICON)]


class Tray:
    """Icon next to the clock: left click shows or hides, right click opens a menu. Callbacks run on its own thread."""
    CLICK = 0x8001  # WM_APP + 1

    def __init__(self, on_flip, on_quit):
        self.on_flip, self.on_quit = on_flip, on_quit
        # Own DLL handle: the types declared here must not affect the other user32 calls.
        self.user32 = u = ctypes.WinDLL("user32")
        self.notify = ctypes.WinDLL("shell32").Shell_NotifyIconW
        self.notify.argtypes = wintypes.DWORD, ctypes.POINTER(NotifyIcon)
        message = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *message)
        u.DefWindowProcW.argtypes, u.DefWindowProcW.restype = message, ctypes.c_ssize_t
        u.PostMessageW.argtypes = message
        u.CreateWindowExW.restype = wintypes.HWND
        u.SetWindowLongPtrW.argtypes = wintypes.HWND, ctypes.c_int, proc
        u.SetWindowLongPtrW.restype = ctypes.c_void_p
        u.LoadImageW.argtypes = wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT
        u.LoadImageW.restype = u.CreatePopupMenu.restype = wintypes.HANDLE
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.AppendMenuW.argtypes = wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR
        u.TrackPopupMenu.argtypes = (wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     wintypes.HWND, ctypes.c_void_p)
        u.DestroyMenu.argtypes = [wintypes.HMENU]
        self.proc = proc(self.handle)  # kept: Windows calls it for as long as the window exists
        ready = threading.Event()
        threading.Thread(target=self.loop, args=(ready,), daemon=True).start()
        ready.wait()

    def loop(self, ready):
        u, msg = self.user32, wintypes.MSG()
        self.restarted = u.RegisterWindowMessageW("TaskbarCreated")
        # Hidden but top-level: a message-only window would not hear that the taskbar restarted.
        hwnd = u.CreateWindowExW(0, "STATIC", "Deadlock Helper tray", 0, 0, 0, 0, 0, None, None, None, None)
        side = u.GetSystemMetrics(49)  # SM_CXSMICON
        icon = u.LoadImageW(None, str(HERE / "icon.ico"), 1, side, side, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        self.data = NotifyIcon(size=ctypes.sizeof(NotifyIcon), hwnd=hwnd, id=1, flags=7,  # MESSAGE | ICON | TIP
                               message=self.CLICK, icon=icon, tip="Deadlock Helper")
        u.SetWindowLongPtrW(hwnd, -4, self.proc)  # GWLP_WNDPROC
        self.added = bool(self.notify(0, self.data))  # NIM_ADD
        ready.set()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))

    def handle(self, hwnd, message, wparam, lparam):
        if message == self.CLICK:
            if lparam == 0x0202:  # WM_LBUTTONUP
                self.on_flip()
            elif lparam == 0x0205:  # WM_RBUTTONUP
                self.menu(hwnd)
            return 0
        if message == self.restarted:
            self.notify(0, self.data)
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def menu(self, hwnd):
        u, at = self.user32, wintypes.POINT()
        menu = u.CreatePopupMenu()
        u.AppendMenuW(menu, 0, 1, "Show or hide")
        u.AppendMenuW(menu, 0, 2, "Quit")
        u.GetCursorPos(ctypes.byref(at))
        u.SetForegroundWindow(hwnd)  # otherwise the menu stays open when you click elsewhere
        choice = u.TrackPopupMenu(menu, 0x0100, at.x, at.y, 0, hwnd, None)  # TPM_RETURNCMD
        u.PostMessageW(hwnd, 0, 0, 0)
        u.DestroyMenu(menu)
        if choice:
            (self.on_flip if choice == 1 else self.on_quit)()

    def remove(self):
        self.notify(2, self.data)  # NIM_DELETE


UNSAID = {"You are dead"}  # advice on the map that is shown but not read aloud


@functools.cache
def windows_voice():
    """(Windows' speech object, its Speak function). Only for the window's thread, which COM ties it to."""
    ole32, voice = ctypes.oledll.ole32, ctypes.c_void_p()
    ole32.CoInitialize(None)
    ole32.CoCreateInstance(uuid.UUID("96749377-3391-11D2-9EE3-00C04F797396").bytes_le, None, 23,  # SpVoice, CLSCTX_ALL
                           uuid.UUID("6C44DF74-72B9-4992-A1EC-EF996E0422D4").bytes_le, ctypes.byref(voice))  # ISpVoice
    return voice, ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p)(20, "Speak")


def say(text):
    """Reads it aloud after what is already being said, in English if Windows has such a voice. OSError without voice or sound.

    Does not wait for the end, but the first call takes up to a second.
    """
    voice, speak = windows_voice()
    speak(voice, f'<voice optional="Language=409">{html.escape(text)}</voice>', 1 | 8, None)  # ASYNC | IS_XML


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
        self.key_code = s.get("key_code", KEYS.get(self.key))
        self.items, self.heroes = {}, {}
        self.matchups, self.asked = {}, set()  # (hero, or None for all heroes; Street Brawl?) -> data.matchups()
        self.lanes = {}  # (hero, enemy on the same lane, or None for any lane) -> data.load_lane()
        self.icons, self.images_ready = {}, False
        self.show_options = self.folded = False
        self.status, self.drawn, self.dialog = "Loading…", None, None
        self.last_hero = self.shown = None  # shown: the item suggested first
        self.said = None  # last advice on the map read aloud
        self.game_build, self.next_check = None, 0  # (hero, ID) last seen in the game's file
        self.new_version = None  # update.find()
        self.jobs = queue.Queue()
        self.log = LiveLog(find_log())
        self.purchases, self.bag = Purchases(), None
        self.recorder = Recorder(MATCHES)

        self.root = root = tk.Tk()
        self.mod_status = tk.StringVar(root, "Not checked yet" if self.log.path else "Deadlock not found")
        self.voice = tk.BooleanVar(root, s.get("voice", False))
        root.title("Deadlock Helper")
        root.report_callback_exception = lambda *error: logging.error("Error in the window", exc_info=error)
        self.dpi, self.zoom = root.winfo_fpixels("1i") / 96, 1
        self.dragging = False
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=BG)
        # Where you put the windows: they are drawn elsewhere only while they would leave the screen.
        x, y = self.on_screen(s.get("pos", [40, 160]), [40, 160])
        self.at = {root: (x, y)}
        self.frame = tk.Frame(root, bg=BG, padx=10, pady=8)
        self.frame.pack()
        self.move = tk.Toplevel(root)
        self.move.overrideredirect(True)
        self.move.attributes("-topmost", True)
        self.set_opacity(s.get("opacity", 97))
        self.at[self.move] = self.on_screen(s.get("move_pos", [x, y - int(110 * self.dpi)]), [40, 40])
        card = tk.Frame(self.move, bg=CARD, padx=10, pady=6)
        card.pack()
        self.move_texts = [tk.Label(card, text=value, fg=color, bg=CARD, justify="left", anchor="w")
                           for value, color in (("WHAT TO DO NOW", DIM), ("", ACCENT), ("", FG))]
        for label in self.move_texts:
            label.pack(fill="x")
        self.move_line = tk.Frame(card, bg=CARD, height=1)  # keeps the width whatever the text
        self.move_line.pack()
        for w in (card, *self.move_texts):
            self.make_handle(w)
        self.resize(s.get("size", 100), s.get("width", 100))
        self.no_activate()
        self.visible = True
        self.hotkey = Hotkey(lambda: self.jobs.put(self.flip_visible))
        self.key_error = not self.hotkey.set(self.key_code)
        # Quit is deferred: destroying the window in the middle of tick() would break the rest of it.
        self.tray = Tray(lambda: self.jobs.put(self.flip_visible),
                         lambda: self.jobs.put(lambda: self.root.after(0, self.quit)))
        self.run(self.load_all)
        if getattr(sys, "frozen", False):  # from the code, Git does it
            self.run(self.find_update)
        self.check_mod()
        self.tick()

    def on_screen(self, wanted, fallback):
        x, y = wanted
        there = ctypes.windll.user32.MonitorFromPoint(wintypes.POINT(x + 50, y + 20), 0)
        return (x, y) if there else tuple(fallback)  # its screen is no longer there

    def spot(self, window):
        """(x, y, width, height) that keeps it inside the screen."""
        window.update_idletasks()  # for its size
        size = window.winfo_reqwidth(), window.winfo_reqheight()
        return *inside(*self.at[window], *size, work_area(*self.at[window])), *size

    def place(self, window):
        x, y, *_ = spot = self.spot(window)
        if window is self.move:
            main = self.spot(self.root)
            # The overlay had to leave its place, or the windows no longer have the size they were placed for.
            if main[:2] != tuple(self.at[self.root]) or (self.size, self.width) != (100, 100):
                x, y = aside(spot, main, work_area(*self.at[window]))
        window.geometry(f"+{x}+{y}")

    def set_opacity(self, percent):
        self.opacity = round(float(percent))  # the slider gives text
        for window in (self.root, self.move):
            window.attributes("-alpha", self.opacity / 100)

    def resize(self, size, width):
        """In percent, by steps of 5: each new size draws everything again and loads its own images."""
        self.size, self.width = (5 * round(float(value) / 5) for value in (size, width))  # the sliders give text
        self.px = self.dpi * self.size / 100
        self.fit = LAYOUTS[0], None, None  # last layout, its height and the room it had
        wide = self.wide(1)
        for label, points, weight in zip(self.move_texts, (8, 13, 9), ("normal", "bold", "normal")):
            label.configure(font=self.font(points, weight, 1), wraplength=wide)
        self.move_line.configure(width=wide)
        self.place(self.root)
        self.place(self.move)

    def wide(self, zoom):
        """Width of the text, in pixels."""
        return int(3 * self.width * self.px * zoom)

    def font(self, size, weight="normal", zoom=None):
        """In pixels: Tk would keep the old size of a font given in points."""
        return "Segoe UI", -round(size * 96 / 72 * self.px * (zoom or self.zoom)), weight

    def no_activate(self):
        """Clicking the overlay does not take the keyboard away from the game."""
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        self.hwnds = [ctypes.c_void_p(user32.GetParent(w.winfo_id()) or w.winfo_id()) for w in (self.root, self.move)]
        for hwnd in self.hwnds:
            style = user32.GetWindowLongW(hwnd, -20)
            user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)  # NOACTIVATE | TOOLWINDOW

    def let_clicks_through(self, on):
        """While you aim, the mouse goes through the overlay: a click on it would interrupt your aim."""
        user32 = ctypes.windll.user32
        for hwnd in self.hwnds:
            style = user32.GetWindowLongW(hwnd, -20)
            wanted = style | 0x20 if on else style & ~0x20  # TRANSPARENT; needs LAYERED, which -alpha sets
            if wanted != style:
                user32.SetWindowLongW(hwnd, -20, wanted)

    def flip_visible(self):
        self.visible = not self.visible
        self.dragging = False  # a hidden window does not hear the button go up
        # ShowWindow rather than deiconify: showing again must not take the keyboard away from the game.
        for hwnd in self.hwnds:
            ctypes.windll.user32.ShowWindow(hwnd, 4 if self.visible else 0)  # SHOWNOACTIVATE / HIDE

    def set_key(self, name, code):
        self.key, self.key_code = name, code
        self.key_error = not self.hotkey.set(code)
        self.save()

    def key_pressed(self, e):
        """The next key pressed in the settings becomes the shortcut. On Windows, Tk's keycode is the Windows key code."""
        if e.keycode not in MODIFIERS:
            if e.keysym == "Escape":
                self.set_key("None", None)
            else:
                self.set_key(e.keysym.upper() if len(e.keysym) == 1 else e.keysym, e.keycode)
            self.fill_dialog()
        return "break"

    # -- network jobs, off the UI thread

    def run(self, work, *args):
        def target():
            try:
                self.jobs.put(work(*args))
            except ValueError as e:
                message = str(e)
                self.jobs.put(lambda: self.set_status(message))
            except OSError as e:
                message = f"Network unavailable ({type(e).__name__})."
                self.jobs.put(lambda: self.set_status(message))
            except Exception as e:
                logging.exception("Error in a background job")
                message = f"Unexpected error ({type(e).__name__}): details in errors.log."
                self.jobs.put(lambda: self.set_status(message))
        threading.Thread(target=target, daemon=True).start()

    def load_all(self):
        try:
            items, heroes = load_assets(game_language(self.log.path))
        except OSError:
            return lambda: self.later("Network unavailable", self.load_all)

        def apply():
            self.items, self.heroes = items, heroes
            self.set_status("" if self.builds else "Loading build…")
            self.run(self.load_icons, items)
            self.run(self.load_builds)
        return apply

    def find_update(self):
        update.clean()
        found = update.find()

        def apply():
            self.new_version = found
        return apply

    def start_update(self):
        found, self.new_version = self.new_version, None
        self.set_status("Downloading the update: the overlay will restart by itself.")

        def work():
            try:
                update.start(update.prepare(*found))
            except (OSError, ValueError):
                logging.exception("Update failed")

                def failed():
                    self.new_version = found
                    self.set_status("The update could not be downloaded: try again later.")
                return failed
            return lambda: self.root.after(0, self.leave)  # deferred like Quit
        self.run(work)

    def leave(self):
        """Quits at once: a statistics download could otherwise keep the program, and so the update, waiting."""
        self.quit()
        os._exit(0)

    def later(self, message, work):
        self.set_status(f"{message}: trying again in a minute.")
        self.root.after(60000, self.run, work)

    def load_builds(self):
        """Refreshes the builds, or loads the default one. Meanwhile, the local copies are already shown."""
        def one(build_id):
            try:
                return load_build(build_id)
            except (OSError, ValueError):
                return None
        ids = list(self.builds) or [DEFAULT_BUILD]
        with ThreadPoolExecutor(8) as pool:
            found = dict(zip(ids, pool.map(one, ids)))

        def apply():
            fresh = {i: b for i, b in found.items() if b and (i in self.builds or not self.builds)}  # not one removed meanwhile
            self.builds.update(fresh)
            if self.current not in self.builds:
                self.current = next(iter(self.builds), None)
            self.set_status("Build not refreshed: using the local copy." if None in found.values() else "")
            self.save()
            if not self.builds:
                self.later("No build could be loaded", self.load_builds)
        return apply

    def load_matchups(self, hero, brawl):
        found = load_matchups(self.items, hero, brawl)

        def apply():
            self.matchups[hero, brawl] = found
            if not found:  # try again in a minute
                self.root.after(60000, self.asked.discard, (hero, brawl))
        return apply

    def load_lane(self, hero, enemy):
        found = load_lane(self.items, hero, enemy)

        def apply():
            self.lanes[hero, enemy] = found
            if not found:  # try again in a minute
                self.root.after(60000, self.asked.discard, (hero, "lane", enemy))
        return apply

    def load_icons(self, items):
        load_images(items)

        def apply():
            self.images_ready = True
        return apply

    def icon(self, item_id, size):
        """Scaled-down item image, or "" if it is missing: Tk then shows only the text."""
        size = round(size * self.px * self.zoom)
        if (item_id, size) not in self.icons:
            try:
                full = self.tk.PhotoImage(master=self.root, file=IMAGES / f"{item_id}.png")
            except self.tk.TclError:
                return ""
            self.icons[item_id, size] = full.subsample(max(1, round(full.width() / size)))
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
        try:
            write_json(SETTINGS, {
                "builds": self.builds, "current": self.current, "enemies": self.enemies,
                "owned": sorted(self.owned), "clock": self.clock, "key": self.key,
                "key_code": self.key_code, "voice": self.voice.get(), "opacity": self.opacity,
                "size": self.size, "width": self.width,
                "pos": self.at[self.root], "move_pos": self.at[self.move],
            })
        except OSError:  # locked or full disk: the overlay must still run, and quit
            self.set_status("Settings could not be saved.")

    def select(self, build_id):
        self.set_status("")
        if build_id != self.current:
            old, self.current = self.builds.get(self.current), build_id
            if old and old["hero"] == self.builds[build_id]["hero"]:
                self.save()  # same match: keep the ticked items and the damage read
            else:
                self.new_game()

    def remove_build(self):
        """Removes the build in use, for another one of the same hero if possible. The last one stays."""
        removed = self.current
        others = [i for i in self.builds if i != removed]
        if removed not in self.builds or not others:
            return
        hero = self.builds[removed]["hero"]
        self.select(next((i for i in others if self.builds[i]["hero"] == hero), others[0]))
        del self.builds[removed]
        self.save()
        self.fill_dialog()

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
            except OSError:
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
        self.builds[build["id"]] = build
        self.select(build["id"])
        self.fill_dialog()

    def toggle(self, item_id):
        self.owned ^= {item_id}
        self.save()

    def new_game(self):
        self.owned, self.purchases = set(), Purchases()  # what you are carrying will be ticked again
        self.log.forget_damage()
        self.save()

    def clear_match(self):
        """The New match button. Items already read stay known, otherwise the next tick would tick them all again."""
        seen = self.purchases
        self.new_game()
        self.purchases = seen

    def mod_status_job(self):
        status = purchase_mod.status(self.log.path.parent)
        return lambda: status and self.mod_status.set(status)

    def check_mod(self):
        """Again every 5 s: a game update or a mod manager may turn the mod off at any time."""
        if self.log.path:
            self.run(self.mod_status_job)
            self.root.after(5000, self.check_mod)

    def change_mod(self, change, done):
        """change is purchase_mod.install or purchase_mod.remove."""
        if not self.log.path:
            return self.show_mod_result("Deadlock was not found on this PC.", False)
        self.mod_result.configure(text="")  # so that clicking again visibly does something

        def work():
            try:
                change(self.log.path.parent)
            except PermissionError:
                return lambda: self.show_mod_result("Close Deadlock, then try again.", False)
            except (OSError, ValueError) as e:
                message = f"The mod could not be changed: {e.strerror or e}." if isinstance(e, OSError) else str(e)
                return lambda: self.show_mod_result(message, False)

            show_status = self.mod_status_job()

            def apply():
                show_status()
                self.show_mod_result(done, True)
            return apply
        self.run(work)

    def show_mod_result(self, text, ok):
        self.set_status(text)
        if self.dialog.winfo_exists():  # Settings may have been closed since the click
            self.mod_result.configure(text=("✓ " if ok else "✗ ") + text, foreground="#1a7f37" if ok else "#b42318")

    def hero(self, live, brawl):
        """Whose statistics to use. Street Brawl needs no build, so there the hero you play comes first."""
        return brawl and live and live["me"]["hero"] or self.builds.get(self.current, {}).get("hero")

    def tick(self):
        # Scheduled first: after an error below, the key and Quit must still work. Short enough for the key to respond quickly.
        self.root.after(100, self.tick)
        while not self.jobs.empty():
            self.jobs.get()()
        self.let_clicks_through(game_active() and not cursor_shown())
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
            brawl = self.log.draft() is not None
            for hero in (self.hero(live, brawl), None):
                if (hero, brawl) not in self.asked:
                    self.asked.add((hero, brawl))
                    self.run(self.load_matchups, hero, brawl)
            hero = self.hero(live, brawl)
            if live and hero and not brawl:
                for enemy in (None, *(e["hero"] for e in live["enemies"] if e["lane"])):
                    if (hero, "lane", enemy) not in self.asked:
                        self.asked.add((hero, "lane", enemy))
                        self.run(self.load_lane, hero, enemy)
        playing = None if self.log.outside else live
        if playing:
            taken = self.log.taken()
            self.recorder.add({**live, "build": self.current, "owned": sorted(self.owned),
                               "brawl": self.log.draft() is not None, "purchases_read": self.bag is not None, "taken": taken if taken[1] else None}, time.monotonic())
        self.draw_move(playing)
        if not self.dragging:  # drawing again would destroy the title being dragged
            self.draw(live)
        if playing and self.log.draft() is None and self.voice.get():
            self.say_new(self.move_texts[1]["text"])

    def say_new(self, move):
        """Reads the advice on the map aloud if it changed. Only its title: the reason is long, and its numbers change all the time."""
        if move != self.said and move not in UNSAID:
            self.said = move  # first, so that a failure is not tried again at each tick
            try:
                say(move)
            except OSError:
                self.set_status("The advice could not be read aloud: check the sound and voices of Windows.")

    # -- drawing

    def draw_move(self, live):
        if not live:
            words = "Waiting for a match", "The advice comes once your team is detected."
        elif self.log.draft() is not None:
            words = "Street Brawl", "No advice for this mode."
        else:
            words = next_move(live, self.move_texts[1]["text"])
        changed = [(label, value) for label, value in zip(self.move_texts[1:], words) if label["text"] != value]
        for label, value in changed:
            label.configure(text=value)
        if changed and not self.dragging:
            self.place(self.move)

    def setup(self):
        """What is left to do before the overlay can follow a match, in words."""
        if not self.log.path:
            return ["Deadlock was not found on this PC: install it with Steam, then restart the overlay."]
        steps = []
        if self.mod_status.get() == purchase_mod.NOT_INSTALLED:
            steps.append("To detect your matches, close Deadlock and click \"Install the mod\" in Settings. "
                         "It adds a folder and up to three lines to the game's gameinfo.gi; \"Remove the mod\" undoes it.")
        if not self.log.path.exists():
            steps.append("In Steam, right-click Deadlock, open Properties and add -condebug to the launch options, then start the game.")
        return steps

    def draw(self, live):
        # Only what is shown or changes the advice: a death or an assist must not redraw the window.
        enemies = ([{"hero": e["hero"], "souls": e["souls"], "kills": e["kills"]} for e in live["enemies"]] if live and live["enemies"]
                   else [{"hero": h, "souls": None} for h in self.enemies])
        me = live and live["me"]["hero"]
        setup = self.setup()
        now = stage(live)
        minute = live["clock"] // 60 if live and live["clock"] is not None else None
        rivals = [e["hero"] for e in live["enemies"] if e["lane"]] if minute is not None and minute < LANE_MINUTES else []
        names = self.log.held() if live and self.bag is not None else set()
        held = recognized(names, self.items)
        draft = self.log.draft()
        taken = self.log.taken()
        share = f"{taken[0] / taken[1]:.0%} bullet, {1 - taken[0] / taken[1]:.0%} spirit" if taken[1] else ""
        area = work_area(*self.at[self.root])
        key = repr((area, self.at, self.size, self.width, me, draft, bool(live), enemies, now and int(now), minute, rivals, sorted(held), self.current, sorted(self.owned), share, taken[1] // 500,
                    self.show_options, self.folded, self.status, self.key, self.key_error, len(self.items),
                    self.bag is None, self.log.unread + self.purchases.unknown, self.mod_status.get(), setup, self.new_version,
                    self.builds.get(self.current), self.images_ready,
                    [hero for hero, found in (*self.matchups.items(), *self.lanes.items()) if found]))
        if key == self.drawn:
            return
        self.drawn = key
        # Down to the bottom of the screen, but a window placed low moves up rather than becoming tiny.
        full = area[3] - area[1]
        room = max(area[3] - self.at[self.root][1], full * 3 // 4)
        # A size you chose is kept as long as possible: the build goes beside the advice before the text shrinks.
        layouts = LAYOUTS if self.size == 100 else sorted(LAYOUTS, key=lambda layout: (-layout[0], layout[1]))
        old, least = self.frame, {}  # beside -> about the height at zoom 1
        try:
            for n, (zoom, beside) in enumerate([self.fit[0], *layouts]):  # first as before: most redraws only change a number
                limit = full if beside and self.px * zoom < .8 else room  # rather move up than be hard to read
                if least.get(beside, 0) * zoom > limit and (zoom, beside) != LAYOUTS[-1]:
                    continue  # drawing takes time: skip what cannot fit
                self.zoom = zoom
                if self.frame is not old:
                    self.frame.destroy()
                self.frame = self.tk.Frame(self.root, bg=BG, padx=10, pady=8)  # shown once it fits, so that the tries are not seen
                self.paint(beside, live, enemies, me, setup, now, minute, rivals, held, draft, taken, share)
                self.root.update_idletasks()
                height = self.frame.winfo_reqheight()
                fits = height <= limit and self.frame.winfo_reqwidth() <= area[2] - area[0]
                if fits and (n or zoom == 1 and not beside) or not n and self.fit[1:] == (height, room):
                    break
                if n:
                    least[beside] = height / zoom
            self.fit = (zoom, beside), height, room
        finally:  # after an error, the old window must not stay above the next ones
            old.destroy()
            self.frame.pack()
        self.place(self.root)
        self.place(self.move)

    def paint(self, beside, live, enemies, me, setup, now, minute, rivals, held, draft, taken, share):
        """Fills the frame at the current zoom, with the build under the advice or beside it."""
        tk = self.tk
        f = tk.Frame(self.frame, bg=BG)
        f.pack(side="left", anchor="n")
        wrap = self.wide(self.zoom)

        def text(parent, value, color=FG, size=9, bold=False, **pack):
            label = tk.Label(parent, text=value, fg=color, bg=parent["bg"], justify="left", anchor="w",
                             wraplength=wrap, font=self.font(size, "bold" if bold else "normal"))
            label.pack(**{"anchor": "w", "fill": "x", **pack})
            return label

        def button(parent, value, command, side="right"):
            tk.Button(parent, text=value, command=command, bg=RAISED, fg=FG, activebackground=ACCENT, relief="flat",
                      bd=0, padx=7, pady=2, takefocus=0, font=self.font(9)).pack(side=side, padx=(4, 0))

        bar = tk.Frame(f, bg=BG, width=wrap)
        bar.pack(fill="x")
        button(bar, "✕", self.quit)
        button(bar, "▾" if self.folded else "▴", self.fold)
        button(bar, "Settings", self.open_dialog)
        title = text(bar, "Deadlock Helper", ACCENT, 10, True, side="left")
        for w in (bar, title):
            self.make_handle(w)
        tk.Frame(f, bg=BG, width=wrap, height=1).pack()

        if self.key_error:
            text(f, f"The {self.key} key is already taken: choose another one in Settings.", ACCENT)
        if self.mod_status.get() == purchase_mod.OUT_OF_DATE:
            text(f, "Deadlock changed its interface: click \"Remove the mod\" in Settings.", ACCENT)
        elif self.mod_status.get() == purchase_mod.TURNED_OFF:
            text(f, "The mod was turned off (by a game update or a mod manager): click \"Install the mod\" in Settings.", ACCENT)
        elif self.mod_status.get() == purchase_mod.OLD:
            text(f, "The mod is older than the overlay: close Deadlock and click \"Install the mod\" in Settings.", ACCENT)
        for step in setup:
            text(f, step, ACCENT)
        if self.new_version:
            row = tk.Frame(f, bg=BG)
            row.pack(fill="x", pady=(4, 0))
            button(row, f"Update to {self.new_version[0]}", self.start_update)
            text(row, "New version available", ACCENT)
        if self.status:
            text(f, self.status, DIM)
        if draft is not None and self.items:
            return self.draw_draft(f, text, draft, enemies, self.hero(live, True))
        build = self.builds.get(self.current)
        if not build or not self.items:
            return

        known = (build, enemies, self.owned, self.items, self.heroes, taken,
                 self.matchups.get((build["hero"], False)), self.matchups.get((None, False)), now)
        gun, tips = advise(*known, self.shown)
        self.shown = tips[0][0] if tips else None
        # As if the first item was bought: its threat needs no second answer.
        later = (build, enemies, self.owned | {i for i, _ in tips[:1]}, *known[3:])
        late = advise(*later, t4=True)[1] if is_late(build, self.owned, self.items, now) else []
        late = [t for t in late if t[0] != self.shown]
        then = [t for t in tips[1:] if t[0] not in dict(late)]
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

        def rows(card, tips):
            for item_id, why in tips:
                row = tk.Frame(card, bg=CARD)
                row.pack(fill="x", pady=(3, 0))
                button(row, "Bought", lambda i=item_id: self.toggle(i))
                text(row, f" {self.items[item_id]['name']} · {remaining_cost(item_id, self.owned, self.items)}",
                     SLOT.get(self.items[item_id]["slot"], FG), 10, True
                     ).configure(image=self.icon(item_id, 28), compound="left")
                text(card, why, DIM, 8)

        usual = self.lanes.get((build["hero"], None)) or {}
        against = {e: self.lanes.get((build["hero"], e)) for e in rivals}
        lane = [t for t in lane_tips(build, rivals, self.owned, self.items, self.heroes, usual, against) if t[0] != self.shown]
        if lane:
            card = tk.Frame(f, bg=CARD, padx=8, pady=6)
            card.pack(fill="x", pady=(6, 0))
            text(card, "IF YOUR LANE IS HARD", DIM, 8)
            rows(card, lane)
        if minute is not None and (old := to_sell(build, held, self.items, usual, minute)):
            text(f, "You can sell: " + ", ".join(self.items[i]["name"] for i in old) + " (not in your build)", ACCENT, pady=(6, 0))
        if late:
            card = tk.Frame(f, bg=CARD, padx=8, pady=6)
            card.pack(fill="x", pady=(6, 0))
            text(card, "LATE GAME: T4 TO CHOOSE AGAINST THIS TEAM", DIM, 8)
            rows(card, late)
        if self.folded:
            return

        card = tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        text(card, "THEN", DIM, 8)
        if gun is None:
            text(card, "Start a match with the mod installed, or choose the enemies in Settings.")
        else:
            ranked = sorted((e for e in enemies if e["hero"] in self.heroes), key=lambda e: -(e["souls"] or 0))
            text(card, " · ".join(self.heroes[e["hero"]]["name"] + (f" {e['souls'] / 1000:.1f}k" if e["souls"] else "")
                                  for e in ranked))
            text(card, f"You took: {share} (measured)" if share else "You took: not read yet, using the estimate", DIM)
            urgent, verdict = survive(*known)
            if verdict and not urgent:  # when urgent, it is already said under the item
                text(card, verdict)
            for threat in answered(enemies, self.owned, self.items, self.heroes, self.matchups.get((None, False))):
                text(card, threat)
            text(card, f"Enemy team: about {gun:.0%} bullet, {1 - gun:.0%} spirit (estimate)", DIM)
            if not (self.matchups.get((build["hero"], False)) and self.matchups.get((None, False))):
                text(card, "Match statistics incomplete (loading or offline): partial advice.", DIM)
            rows(card, then)
            if not then and not late:
                text(card, "Nothing else stands out: follow your build.")

        if beside:
            f = tk.Frame(self.frame, bg=BG)
            f.pack(side="left", anchor="n", padx=(10, 0))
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
                          takefocus=0, pady=0, font=self.font(9),
                          command=lambda i=m["id"]: self.toggle(i)).grid(row=n // 2, column=n % 2, sticky="ew")
        row = tk.Frame(f, bg=BG)
        row.pack(fill="x", pady=(6, 0))
        button(row, "Hide options" if self.show_options else "Show options", self.flip_options, "left")
        button(row, "New match", self.clear_match, "left")
        text(f, "● Match detected" if live else "○ No match detected: manual mode",
             SLOT["vitality"] if live else DIM, 8, pady=(4, 0))
        if self.bag is None:
            text(f, f"● Purchase mod active, but {self.log.unread} unreadable: open the shop" if self.log.unread
                 else "○ Purchases not detected: tick them by hand", DIM, 8)
        elif missed := self.log.unread + self.purchases.unknown:
            text(f, f"● Purchases detected, but {missed} uncertain: check the ticks", ACCENT, 8)
        else:
            text(f, "● Purchases detected", SLOT["vitality"], 8)
        if self.key_code and not self.key_error:
            text(f, f"{self.key}: show or hide", DIM, 8)

    def draw_draft(self, f, text, draft, enemies, hero):
        """Street Brawl: there is no shop, so the choices replace the build."""
        card = self.tk.Frame(f, bg=CARD, padx=8, pady=6)
        card.pack(fill="x", pady=(6, 0))
        text(card, f"STREET BRAWL · {self.heroes.get(hero, {}).get('name', '?')}", DIM, 8)
        stats = self.matchups.get((hero, True)), self.matchups.get((None, True))
        if not draft:
            text(card, "Waiting for the next choice.")
        elif not any(stats):
            text(card, "Statistics not loaded yet: no ranking.", ACCENT)
        ranked = rank_draft(draft, enemies, self.items, self.heroes, *stats)
        for n, (item_id, name, points, why) in enumerate(ranked):
            best = n == 0 and points is not None and any(stats)
            if best:
                text(card, "PICK", ACCENT, 9, True)
            text(card, f" {name}", SLOT.get(self.items.get(item_id, {}).get("slot"), FG), 13 if best else 10, True,
                 pady=(3, 0)).configure(image=self.icon(item_id, 48 if best else 28), compound="left")
            text(card, why, DIM, 8)
        names = [self.heroes[e["hero"]]["name"] for e in enemies if e["hero"] in self.heroes]
        text(card, "Against " + ", ".join(names) if names else "Enemies unknown: ranked for your hero only.", DIM, 8, pady=(4, 0))

    def flip_options(self):
        self.show_options = not self.show_options

    def fold(self):
        self.folded = not self.folded

    def make_handle(self, widget):
        """Its window can be moved by dragging it."""
        widget.bind("<ButtonPress-1>", self.grab)
        widget.bind("<B1-Motion>", self.drag)
        widget.bind("<ButtonRelease-1>", self.drop)

    def grab(self, e):
        window = e.widget.winfo_toplevel()
        self.origin, self.dragging = (e.x_root - window.winfo_x(), e.y_root - window.winfo_y()), True

    def drag(self, e):
        window = e.widget.winfo_toplevel()
        self.at[window] = x, y = e.x_root - self.origin[0], e.y_root - self.origin[1]
        window.geometry(f"+{x}+{y}")

    def drop(self, e):
        self.dragging = False
        self.place(e.widget.winfo_toplevel())
        self.save()

    def quit(self):
        self.save()
        self.tray.remove()
        self.root.destroy()

    # -- settings: a normal window, because the keyboard is needed

    def open_dialog(self):
        if self.dialog and self.dialog.winfo_exists():
            return self.dialog.lift()
        self.dialog = self.tk.Toplevel(self.root, padx=14, pady=12)
        self.dialog.title(f"Deadlock Helper {update.VERSION}: settings")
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
        box.grid(row=1, column=0, sticky="ew", pady=(2, 8))
        ttk.Button(d, text="Remove", command=self.remove_build, state="normal" if len(ids) > 1 else "disabled"
                   ).grid(row=1, column=1, sticky="ew", padx=(6, 0), pady=(2, 8))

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
        keys = ttk.Button(d, text=self.key)

        def listen():
            keys.configure(text="Press a key (Esc: none)")
            keys.bind("<Key>", self.key_pressed)
            keys.focus_set()

        def stop(_):
            keys.configure(text=self.key)
            keys.unbind("<Key>")
        keys.configure(command=listen)
        keys.bind("<FocusOut>", stop)
        keys.grid(row=8, column=1, sticky="ew", padx=(6, 0), pady=(8, 0))

        ttk.Label(d, text="Match and purchase detection (close Deadlock first)").grid(row=9, column=0, sticky="w", pady=(8, 0))
        ttk.Label(d, textvariable=self.mod_status).grid(row=10, column=0, sticky="w")
        for row, label, change, done in ((9, "Install the mod", purchase_mod.install, "Mod installed. Restart Deadlock if it is open."),
                                         (10, "Remove the mod", purchase_mod.remove, "Mod removed.")):
            ttk.Button(d, text=label, command=lambda change=change, done=done: self.change_mod(change, done)
                       ).grid(row=row, column=1, sticky="ew", padx=(6, 0), pady=(8 if row == 9 else 2, 0))
        self.mod_result = ttk.Label(d, font=("Segoe UI", 10, "bold"))
        self.mod_result.grid(row=11, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Checkbutton(d, text="Read new map advice aloud", variable=self.voice, command=self.save
                        ).grid(row=12, column=0, columnspan=2, sticky="w", pady=(8, 0))

        def slider(row, name, low, high, value, change):
            """change() takes the value of the slider and returns the one in use."""
            label = ttk.Label(d, text=f"{name}: {value}%")
            label.grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
            scale = ttk.Scale(d, from_=low, to=high, value=value,
                              command=lambda moved: label.configure(text=f"{name}: {change(moved)}%"))
            for released in ("<ButtonRelease>", "<KeyRelease>"):
                scale.bind(released, lambda e: self.save())
            scale.grid(row=row + 1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
            return scale

        def opacity(value):
            self.set_opacity(value)
            return self.opacity

        def size(value):
            self.resize(value, self.width)
            return self.size

        def width(value):
            self.resize(self.size, value)
            return self.width

        def reset():
            for scale in scales:
                scale.set(100)  # also calls its command
            self.save()
        # From 20%: an invisible overlay could not be found again.
        slider(13, "Opacity of the overlay", 20, 100, self.opacity, opacity)
        scales = (slider(15, "Size of the overlay", 70, 150, self.size, size),
                  slider(17, "Width of the overlay", 80, 130, self.width, width))
        ttk.Button(d, text="Default size and width", command=reset).grid(row=19, column=0, columnspan=2, sticky="w", pady=(8, 0))


def first_instance(name="DeadlockHelper"):
    """False if the overlay already runs. Windows frees the name when the program ends, even after a crash."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, name)  # never closed: held until the program ends
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main():
    if sys.argv[1:2] == ["--replace"]:
        return update.take_over(*sys.argv[2:4])
    if not first_instance():  # two overlays would fight over the key and settings.json
        ctypes.windll.user32.MessageBoxW(None, "Deadlock Helper is already running: click its icon next to the clock to show it.",
                                         "Deadlock Helper", 0x40040)  # MB_ICONINFORMATION | MB_TOPMOST
        return
    import tkinter as tk
    from tkinter import ttk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text if Windows is scaled
    except OSError:
        pass
    # Without a console, errors would otherwise leave no trace.
    logging.basicConfig(level=logging.ERROR, format="%(asctime)s %(message)s", handlers=[
        RotatingFileHandler(LOCAL / "errors.log", maxBytes=500_000, backupCount=1, encoding="utf-8", delay=True)])
    try:
        App(tk, ttk).root.mainloop()
    except Exception:
        logging.exception("The overlay stopped")
        raise


if __name__ == "__main__":
    main()
