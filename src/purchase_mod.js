"use strict";

// Writes the items YOU own, the damage YOU take, YOUR Street Brawl choices, the top bar (heroes, souls, score, mid boss
// and clock), the rift and what the minimap shows to the console, as the interface already shows them.
// Reads nothing hidden and triggers no action.
(function () {
  var TAG = "[DLH-ITEMS] ";
  var root = $.GetContextPanel();
  var last = "";
  var quiet = 0;
  var foreign = 0;
  var failure = "";

  // This panel is also used by the scoreboard: only the one in "LowerLeft" is yours.
  // When dead or spectating, it may show another player's items, so wait.
  var where = function () {
    var mine = false;
    for (var p = root; p; p = p.GetParent()) {
      if (p.id === "LowerLeft") mine = true;
      if (p.BHasClass("dead") || p.BHasClass("spec_mode") || p.BHasClass("TeamSpectator")) return "wait";
    }
    return mine ? "mine" : "other";
  };

  // The game does not allow reading a slot's image. The name therefore comes from the shop,
  // where your items' cards have the "owned" class.
  var shop = null;
  var findShop = function () {
    if (shop && shop.IsValid()) return shop;
    var top = root;
    while (top.GetParent()) top = top.GetParent();
    shop = top.FindChildTraverse("CitadelHudHeroShop");
    return shop;
  };

  var cardName = function (card) {
    var label = card.FindChildrenWithClassTraverse("modName")[0];
    var text = String((label && label.text) || "");
    if (text.indexOf("{s:") >= 0) text = String($.Localize(text, card));
    return text.trim().toLowerCase();
  };

  // The cards are only updated once the shop is opened, which automatic purchases do not need. The shop's list of recent
  // purchases is always up to date, but it covers all players and keeps those of previous matches.
  var before = null; // rows already there when your inventory was last empty
  var bought = []; // kept here, as the game drops the oldest rows
  var hadItems = false;
  var readRecent = function (panel, slots) {
    if (!panel) return 0; // not loaded yet: its old rows would then pass for new ones
    var rows = panel.FindChildrenWithClassTraverse("recentPurchase").filter(function (row) {
      return row.BHasClass("isLocalPlayerPurchase");
    }).map(function (row) {
      return { name: String($.Localize("{s:recent_mod_name}", row)).trim().toLowerCase(),
        time: String($.Localize("{s:time_purchased}", row)) };
    });
    if (!before || (hadItems && !slots)) {
      before = rows.map(function (row) { return row.name + "|" + row.time; });
      bought = [];
    }
    hadItems = slots > 0;
    rows.forEach(function (row) {
      if (row.name && row.name.indexOf("{s:") < 0 && before.indexOf(row.name + "|" + row.time) < 0
        && bought.indexOf(row.name) < 0) bought.push(row.name);
    });
    return rows.length;
  };

  var report = function () {
    var slots = root.FindChildrenWithClassTraverse("hasAbility").length;
    var message = { v: 2, panel: root.id, slots: slots, names: [] };
    var panel = findShop();
    var recent = readRecent(panel, slots);
    if (slots) {
      message.recent = bought.slice().sort();
      var owned = panel ? panel.FindChildrenWithClassTraverse("owned") : [];
      var texts = owned.map(cardName);
      message.names = texts.filter(function (name, n) {
        return name && name.indexOf("{s:") < 0 && texts.indexOf(name) === n;
      }).sort();
      // Enough to understand a failed read without guessing.
      if (message.names.length < slots) {
        message.debug = {
          shop: !!panel,
          cards: panel ? panel.FindChildrenWithClassTraverse("mod_view").length : 0,
          owned: owned.length,
          recent: recent,
          text: texts[0] || "",
        };
      }
    }
    var line = JSON.stringify(message);
    quiet++;
    if (line !== last || quiet >= 20) {
      $.Msg(TAG + line);
      last = line;
      quiet = 0;
    }
  };

  // The game's damage report (scoreboard and death screen): bullet and spirit share of what you took.
  var lastDamage = "";
  var quietDamage = 0;
  var damageReport = null;
  var reportDamage = function (dead) {
    if (!damageReport || !damageReport.IsValid()) {
      var top = root;
      while (top.GetParent()) top = top.GetParent();
      damageReport = top.FindChildTraverse("CitadelHudDamageReport");
    }
    var panel = damageReport;
    // In "Outgoing" mode the same labels show the damage you deal.
    if (panel && panel.BHasClass("Outgoing")) return;
    var texts = [["weaponDmg", "{i:weapon_damage_percent}"], ["spiritDmg", "{i:ability_damage_percent}"],
      ["DamageValue", "{d:total_damage}"]].map(function (pair) {
      if (!panel) return "";
      // Rows also have a "DamageValue" label, so keep the first one that knows this value.
      var labels = panel.FindChildrenWithClassTraverse(pair[0]).concat(panel.FindChildTraverse(pair[0]) || [], panel);
      var found = labels.map(function (label) { return String($.Localize(pair[1], label)); });
      return found.filter(function (text) { return text.indexOf("{") < 0; })[0] || found[0];
    });
    var numbers = texts.map(function (text) {
      return text.indexOf("{") >= 0 ? NaN : parseInt(text.replace(/<[^>]*>|[^0-9]/g, ""), 10);
    });
    var message = { v: 1, dead: dead, weapon: numbers[0], spirit: numbers[1], total: numbers[2] };
    // Enough to understand a failed read without guessing.
    if (numbers.some(isNaN)) message.debug = { panel: !!panel, visible: !!panel && panel.visible, texts: texts };
    var line = JSON.stringify(message);
    quietDamage++;
    if (line !== lastDamage || quietDamage >= 20) {
      $.Msg("[DLH-DAMAGE] " + line);
      lastDamage = line;
      quietDamage = 0;
    }
  };

  // Street Brawl: the items you are asked to choose from, once their card is revealed.
  var lastDraft = "";
  var quietDraft = 0;
  var draftPanel = null;
  var draftName = function (option) {
    var label = option.FindChildTraverse("ItemName");
    var texts = [String($.Localize("{s:mod_name}", option))];
    if (label) texts.push(String($.Localize("{s:mod_name}", label)), String(label.text || ""));
    return (texts.filter(function (text) { return text && text.indexOf("{") < 0; })[0] || "").trim().toLowerCase();
  };
  var reportDraft = function () {
    if (!draftPanel || !draftPanel.IsValid()) {
      var top = root;
      while (top.GetParent()) top = top.GetParent();
      draftPanel = top.FindChildTraverse("ItemDraft");
    }
    var panel = draftPanel;
    var has = function (name) { return panel.BHasClass(name); };
    // The Christmas Broker shows the same panel in normal matches, hence the check of the game mode.
    var message = { v: 1, options: [], state: [],
      brawl: !!panel && (has("gStreetBrawl") || panel.FindChildrenWithClassTraverse("gStreetBrawl").length > 0) };
    // Enough to understand a failed read without guessing.
    var classes = function (from, names) { return names.filter(function (name) { return from.BHasClass(name); }).join(" "); };
    if (panel) {
      message.state = [panel].concat(["DraftOption1", "DraftOption2", "DraftOption3"].map(function (id) {
        return panel.FindChildTraverse(id);
      })).map(function (from, n) {
        if (!from) return "missing";
        return classes(from, n ? ["selected", "hidden", "anticipation", "dismiss", "reveal"]
          : ["Waiting", "Finish", "ShowLogo", "NoDraftsAvailable", "christmas"]);
      });
    }
    if (message.brawl && !["Waiting", "Finish", "ShowLogo", "NoDraftsAvailable", "christmas"].some(has)) {
      var options = ["DraftOption1", "DraftOption2", "DraftOption3"].map(function (id) {
        return panel.FindChildTraverse(id);
      }).filter(Boolean);
      // Once an item is chosen, the cards keep their old names for a while.
      if (!options.some(function (option) { return option.BHasClass("selected"); })) {
        message.options = options.filter(function (option) {
          return !["hidden", "anticipation", "dismiss"].some(function (name) { return option.BHasClass(name); });
        }).map(function (option) {
          return { name: draftName(option), rare: option.BHasClass("isRare"), enhanced: option.BHasClass("isEnhanced"),
            legendary: option.BHasClass("isLegendary"), bonus: option.BHasClass("hasBonus1") + option.BHasClass("hasBonus2") };
        });
      }
    }
    var line = JSON.stringify(message);
    quietDraft++;
    if (line !== lastDraft || quietDraft >= 20) {
      $.Msg("[DLH-DRAFT] " + line);
      lastDraft = line;
      quietDraft = 0;
    }
  };

  // The top bar: each team's heroes, souls and score, and the clock. Player names are left out.
  var teams = [{ id: "TeamFriendly", side: "friendly" }, { id: "TeamEnemy", side: "enemy" }];
  // Other panels use the same ids for their teams, so find the bar itself first, level by level as it is near the top.
  var topBar = null;
  var findTopBar = function () {
    if (topBar && topBar.IsValid()) return topBar;
    var level = [root];
    while (level[0].GetParent()) level = [level[0].GetParent()];
    topBar = null;
    while (level.length && !topBar) {
      topBar = level.filter(function (panel) { return panel.paneltype === "CitadelHudTopBar"; })[0] || null;
      level = level.reduce(function (next, panel) { return next.concat(panel.Children()); }, []);
    }
    return topBar;
  };
  var shown = function (panel, key) {
    var text = String($.Localize(key, panel));
    return text && text.indexOf("{") < 0 ? text : null;
  };
  var shownNumber = function (panel, key) {
    var number = parseInt(shown(panel, key), 10);
    return isNaN(number) ? null : number;
  };
  // A value is also found from the panels inside a player's, so stop at the first one that knows it.
  var playersIn = function (panel) {
    return panel.Children().reduce(function (found, child) {
      return found.concat(shown(child, "{s:player_name}") === null ? playersIn(child) : child);
    }, []);
  };
  var readClock = function (bar) {
    var label = bar.FindChildTraverse("GameTime");
    if (!label) return null;
    var text = shown(label, "{s:game_clock}") || String(label.text || "").replace(/<[^>]*>/g, "");
    return text && text.indexOf("{") < 0 ? text : null;
  };
  var reportTeams = function () {
    var bar = findTopBar();
    teams.forEach(function (team) {
      var panel = bar && bar.FindChildTraverse(team.id);
      var message = { v: 2, side: team.side, clock: bar ? readClock(bar) : null, players: [] };
      if (panel) {
        message.players = playersIn(panel).map(function (player) {
          return { hid: shownNumber(player, "{i:hero_id}"), hn: shown(player, "{s:hero_name}"), s: shown(player, "{s:gold}"),
            k: shownNumber(player, "{i:kills}"), d: shownNumber(player, "{i:deaths}"), a: shownNumber(player, "{i:assists}"),
            me: player.BHasClass("LocalPlayer"), dead: player.BHasClass("Dead"), near: player.BHasClass("IsInLocalPlayerLane"),
            lane: [1, 4, 6].filter(function (lane) { return player.BHasClass("LaneNum" + lane); })[0] || null };
        });
      }
      // Enough to understand a failed read without guessing.
      if (!message.clock || !message.players.length) {
        message.debug = { bar: !!bar, panel: !!panel, type: panel ? panel.paneltype : "", children: panel ? panel.GetChildCount() : 0 };
      }
      var line = JSON.stringify(message);
      team.quiet = (team.quiet || 0) + 1;
      if (line !== team.last || team.quiet >= 10) {
        $.Msg("[DLH-TEAMS] " + line);
        team.last = line;
        team.quiet = 0;
      }
    });
  };

  // The mid boss and the rift, from the minimap: the top bar only shows the boss as available once it has come back.
  var minimap = null;
  var mapIcons = function (name) {
    if (!minimap || !minimap.IsValid()) {
      var top = root;
      while (top.GetParent()) top = top.GetParent();
      minimap = top.FindChildTraverse("hud_minimap");
    }
    return minimap ? minimap.FindChildrenWithClassTraverse(name) : [];
  };
  var lastMap = "";
  var quietMap = 0;
  var reportMap = function () {
    // Every place where a rift can open has its icon: only the one in use is "active".
    var rift = mapIcons("capture_point").filter(function (icon) { return icon.BHasClass("active"); })[0];
    var line = JSON.stringify({ v: 1, boss: mapIcons("midboss_spawned").length > 0,
      rift: rift ? (rift.BHasClass("koth_warning") ? "soon" : "open") : null });
    quietMap++;
    if (line !== lastMap || quietMap >= 20) {
      $.Msg("[DLH-MAP] " + line);
      lastMap = line;
      quietMap = 0;
    }
  };

  var LANES = ["yellowLane", "blueLane", "greenLane", "purpleLane"];
  // Without "active", the game's style makes an icon fully transparent: you cannot see it, so it must never be written.
  var shownIcon = function (icon) { return icon.visible && icon.BHasClass("active") && !icon.BHasClass("hide_button"); };
  // You, the enemies and the Guardians and Walkers of both teams on the minimap, in % of its size.
  var reportField = function () {
    var all = mapIcons("map_button");
    var icons = all.filter(shownIcon);
    var width = minimap ? minimap.actuallayoutwidth : 0;
    var height = minimap ? minimap.actuallayoutheight : 0;
    var inverted = false; // the game turns the map around for one of the teams
    for (var p = icons[0]; p && !inverted; p = p.GetParent()) inverted = p.BHasClass("invert_map");
    var place = function (icon) {
      var at = [(icon.actualxoffset + icon.actuallayoutwidth / 2) / width, (icon.actualyoffset + icon.actuallayoutheight / 2) / height];
      return at.every(function (part) { return part >= 0 && part <= 1; }) ? at.map(function (part) {
        return Math.round(100 * (inverted ? 1 - part : part));
      }) : null;
    };
    var having = function () {
      var names = Array.prototype.slice.call(arguments);
      return icons.filter(function (icon) { return names.every(function (name) { return icon.BHasClass(name); }); });
    };
    var towers = function (side) {
      return [1, 2].reduce(function (found, tier) {
        return found.concat(having("boss", side, "boss_icon_t" + tier).map(function (icon) {
          return { tier: tier, lane: LANES.filter(function (lane) { return icon.BHasClass(lane); })[0] || null, at: place(icon) };
        }));
      }, []);
    };
    var me = having("player", "localplayer")[0];
    var message = { v: 1, me: me ? place(me) : null, enemies: all.filter(function (icon) {
      return icon.BHasClass("player") && icon.BHasClass("enemy");
    }).map(function (icon) {
      // Never give away an enemy your team does not see.
      return icon.BHasClass("PlayerDead") ? "dead" : shownIcon(icon) ? place(icon) : null;
    }), towers: towers("enemy"), mine: towers("friend") };
    $.Msg("[DLH-FIELD] " + JSON.stringify(message)); // even unchanged: its age counts
  };

  // shortcut: temporary probe to detect fights and the end of a rift, read by hand in console.log;
  // remove it once we know what can be read.
  var probed = {};
  var probe = function (kind, message) {
    var line = "[DLH-PROBE] " + kind + " " + JSON.stringify(message);
    if (line !== probed[kind]) $.Msg(line);
    probed[kind] = line;
  };
  var classesOf = function (panel, names) {
    return names.filter(function (name) { return panel.BHasClass(name); }).join(" ");
  };
  var labelText = function (panel) {
    var text = String((panel && panel.text) || "");
    return text.indexOf("{") >= 0 ? String($.Localize(text, panel)) : text;
  };
  var reportProbe = function () {
    var bar = findTopBar();
    var clock = bar && readClock(bar);
    probe("respawn", teams.map(function (team) {
      var panel = bar && bar.FindChildTraverse(team.id);
      return panel ? playersIn(panel).filter(function (player) { return player.BHasClass("Dead"); }).map(function (player) {
        return [shown(player, "{s:hero_name}")].concat(player.FindChildrenWithClassTraverse("RespawnTimer").map(labelText));
      }) : null;
    }));

    var icons = mapIcons("map_button");
    var place = function (icon) {
      if (!shownIcon(icon)) return "hidden";
      var inWindow = icon.GetPositionWithinWindow ? icon.GetPositionWithinWindow() : null;
      return [icon.actualxoffset, icon.actualyoffset].concat(inWindow ? [inWindow.x, inWindow.y] : []).map(Math.round);
    };
    var describe = function (names) {
      return function (icon) { return [classesOf(icon, names), place(icon)]; };
    };
    var isPlayer = function (icon) { return icon.BHasClass("player"); };
    probe("map", { found: !!minimap, icons: icons.length, players: icons.filter(isPlayer).length,
      size: minimap ? [minimap.actuallayoutwidth, minimap.actuallayoutheight] : null });
    probe("friend", { clock: clock, icons: icons.filter(function (icon) { return isPlayer(icon) && icon.BHasClass("friend"); })
      .map(describe(["localplayer", "PlayerDead", "lowHealth", "visible", "is_visible", "holding_idol"])) });
    probe("objectives", icons.filter(function (icon) {
      return !isPlayer(icon) && ["mid_boss", "capture_point", "idol_spawn", "idol_return_snippet", "rejuv_crystal"]
        .some(function (name) { return icon.BHasClass(name); });
    }).map(describe(["mid_boss", "midboss_spawned", "capture_point", "koth_warning", "active", "visible", "idol_spawn",
      "idol_return_snippet", "rejuv_crystal", "friend", "enemy"].concat(LANES))));
  };

  var ticks = 0;
  var tick = function () {
    if (!root || !root.IsValid()) return;
    try {
      var at = where();
      if (at === "mine") report();
      // Several copies of this script run: one is enough for the damage, the choices and the teams.
      if (at !== "other" && root.id === "ModPurchasedPanelUniversal") {
        reportDamage(at === "wait");
        reportDraft(); // even when dead: you choose between two rounds
        if (ticks++ % 2 === 0) reportTeams(); // the clock changes every second: this halves the size of the log
        reportMap();
        if (ticks % 2 === 0) reportField();
        // Last, so that a failure stops nothing else.
        if (ticks % 5 === 0) reportProbe();
      }
      if (at === "other" && ++foreign > 10) return; // another player's panel: stop
    } catch (error) {
      if (String(error) !== failure) $.Msg("[DLH-ERROR] " + error);
      failure = String(error);
    }
    $.Schedule(1, tick);
  };
  $.Schedule(1, tick);
})();
