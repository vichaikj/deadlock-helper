# Deadlock Helper

An always-on-top window for Deadlock (Windows) that follows a build and suggests what to buy next, from your match and public
statistics.

It only reads what the game writes on this PC and the public [deadlock-api.com](https://deadlock-api.com) API. It does not read
game memory and sends no key presses. The mod it creates only writes what the interface already shows to `console.log`.

## Install

1. Install [Python 3.12](https://www.python.org/downloads/) or later. Nothing else to install.
2. In Steam, open Deadlock's properties and add `-condebug` to the launch options: the game then writes `console.log`.
3. In Deadlock Mod Manager, enable its Live mod: it gives the teams, souls and clock.
4. Start the overlay with `Start Deadlock Helper.bat`, or run `src/create-shortcut.ps1` once to add it to the Start menu.
5. In the overlay, open Settings and click "Create the mod". Add `local/purchase-mod.vpk` with "Add Local Mod" in Deadlock Mod Manager.
   Do this again when `src/purchase_mod.js` changes.

Everything works without the mods, but you then choose the enemies and tick your purchases by hand.

## Use

- The build chosen in the game is followed automatically. Others can be added by ID in Settings.
- F8 shows or hides the overlay (can be changed in Settings). So does its icon next to the clock.
- While you aim, clicks go through the overlay. Its buttons work when the game shows the mouse pointer (shop, menus).

## Known limits

- The game's shop updates its cards late. Automatic purchases are read from its list of recent purchases instead.
- Item and hero names are read in English only.
- The damage you take is known from your first death.

## Files

The code is in `src/`:

| File | Role |
| --- | --- |
| `helper.py` | Window, settings, tray icon and shortcut key |
| `advice.py` | Decides what to buy |
| `live.py` | Reads `console.log` and the last builds used |
| `data.py` | Items, heroes, builds and statistics from the API |
| `game_builds.py` | Decodes the game's file of last used builds |
| `purchase_mod.py`, `purchase_mod.js` | Create the mod |
| `test_helper.py` | Tests: `python src/test_helper.py` |

Kept on this PC in `local/`, ignored by Git: `settings.json`, `cache.json`, `counters/`, `images/`, `matches/` (your matches, without
player names) and `errors.log` (unexpected errors).
