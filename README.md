# Deadlock Helper

Two always-on-top windows for Deadlock (Windows): one follows a build and suggests what to buy next, from your match and public
statistics; the other says what to do now on the map.

It only reads what the game writes on this PC and the public [deadlock-api.com](https://deadlock-api.com) API. It does not read
game memory and sends no key presses. The mod it installs only writes what the interface already shows to `console.log`.

## Install

1. Start `DeadlockHelper.exe`: it needs no other file. It is not signed, so Windows may warn you: click "More info",
   then "Run anyway" if you trust whoever sent it to you.
2. In Steam, open Deadlock's properties and add `-condebug` to the launch options: the game then writes `console.log`.

   <img src="docs/launch-option.gif" width="468" alt="Steam: right-click Deadlock, Properties, General, then type -condebug in the launch options">

3. With Deadlock closed, open the overlay's Settings and click "Install the mod".

The overlay reminds you of steps 2 and 3 until they are done. When a new version is out, it shows an "Update to..." button, which
downloads it, restarts the overlay and keeps your settings. Versions 1.0 and 1.1 cannot update to this single exe: download it by
hand once and delete their folder.

To run it from the code instead of step 1, install [Python 3.12](https://www.python.org/downloads/) or later, with "Add python.exe
to PATH" ticked, and start `Start Deadlock Helper.bat`. `Build Exe.bat` creates the exe in `dist/`.

Without the mod, you choose the enemies and tick your purchases by hand.

## Use

- The build chosen in the game is followed automatically. Others can be added by ID in Settings.
- F8 shows or hides both windows (can be changed in Settings). So does its icon next to the clock.
- To see the game through both windows, lower "Opacity of the overlay" in Settings.
- To make both windows larger or smaller, use "Size of the overlay" and "Width of the overlay" in Settings. If the overlay no longer fits
  your screen, it puts the build beside the advice or makes its text smaller.
- To hear each new advice of the second window (what to do on the map), tick "Read new map advice aloud" in Settings. It uses the voices of Windows.
- To add the overlay to the Start menu, run `src/create-shortcut.ps1` once.
- While you aim, clicks go through the overlay. Its buttons work when the game shows the mouse pointer (shop, menus).

## How it chooses

1. The mod gives the state of the match: heroes, souls, kills, your items and the damage you take.
2. An enemy well ahead of the others in souls and kills becomes a threat if players usually buy counters against that hero (healing,
   debuffs, big abilities, flying, melee or mobility). The best counter then moves up, unless you already have one.
3. Items are ranked from your build, the threats, the damage you take, the usual purchase time and how much they add to your hero's
   chances of winning.
4. In the first 10 minutes, a separate card shows the cheap item (up to 1,600 souls) that players of your hero buy clearly more often
   against the enemies on your lane. Later, the overlay tells you which cheap items you can sell, if your build does not use them.

The second window gives one advice at a time, the first that applies:

1. from 30 min, at least 5 enemies dead, and 2 more than on your team: attack the base;
2. from 20 min, at least 3 enemies dead, and 2 more than on your team: take the Rejuvenator if the mid boss is there;
3. at least 2 more allies dead than enemies: play safe;
4. at least 2 enemies were seen near one of your Walkers in the last 10 s: defend it, or just know about it if you are on the opposite lane;
5. a rift opens or is open: go there;
6. from 10 min, a lane is open: push it and attack its Walker (see below);
7. at least 3 enemies dead, and 2 more than on your team: take a tower or a Walker, or attack the base if none is left;
8. the urn (every 5 min from 10 min) or the next rift comes soon: push your wave, shop and get ready;
9. otherwise: farm, the lane wave first.

Before 8 min, dead players come back too fast to matter, so rules 3 and 7 wait. The next rift is estimated from the last one seen.

A lane is open when its Guardian is down, at least 4 enemies are dead or were seen far away in the last 10 s, and you are near its
Walker, closer than any enemy seen lately. Only enemies your minimap showed count, where it last showed them. Your troopers cannot be
read, so the advice tells you to bring your wave first.

These rules are chosen by hand: they are not proven to win more. Fights that start elsewhere on the map are not detected yet.

## The mod

"Install the mod" puts it in `game/citadel/deadlock_helper` and adds up to three lines to the game's `gameinfo.gi`, so that the game
loads it. "Remove the mod" undoes both. It works with or without Deadlock Mod Manager.

- Settings shows whether it is installed. The game only loads it when it starts.
- A game update or a mod manager can turn it off. The overlay then tells you to click "Install the mod" again.
- After an update, the overlay tells you if the mod must be installed again. `Update Mod.bat` does it from the code.
- If you added an older version in Deadlock Mod Manager, remove it there.

## Known limits

- The game's shop updates its cards late. Automatic purchases are read from its list of recent purchases instead.
- Item and hero names follow the game's language in Steam, read when the overlay starts. Its own texts are in English.
- The voice reads in English, only the titles, not your death, and not in Street Brawl. Without an English voice in Windows, the accent will be off.
- The damage you take is known from your first death.
- Lane advice needs the mod and only follows what players buy more often: it does not prove that the item wins more.
- An enemy's items are not read: a threat is judged from the hero, souls and kills.

## Files

The code is in `src/`:

| File | Role |
| --- | --- |
| `helper.py` | Window, settings, tray icon and shortcut key |
| `threats.py` | Finds which enemies are a threat, and why |
| `advice.py` | Decides what to buy and what to do on the map |
| `live.py` | Reads `console.log` and the last builds used |
| `data.py` | Items, heroes, builds and statistics from the API |
| `game_builds.py` | Decodes the game's file of last used builds |
| `purchase_mod.py`, `purchase_mod.js` | Create and install the mod |
| `update.py` | Updates the exe from the latest GitHub release |
| `test_helper.py` | Tests: `python src/test_helper.py` |

To publish a version, change `VERSION` in `update.py`, then push a tag with the same number, such as `v1.2`: GitHub tests the code,
builds the exe and creates the release.

Kept on this PC in `local/`, ignored by Git, or in `%LOCALAPPDATA%\DeadlockHelper` with the exe: `settings.json`, `cache.json`, `counters/`, `images/`, `matches/` (your matches, with where
the minimap last showed the enemies, without player names) and `errors.log` (unexpected errors).
