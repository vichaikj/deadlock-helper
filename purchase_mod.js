"use strict";

// Writes the items YOU own, the damage YOU take and YOUR Street Brawl choices to the console, as the interface already shows them.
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

  var report = function () {
    var slots = root.FindChildrenWithClassTraverse("hasAbility").length;
    var message = { v: 2, panel: root.id, slots: slots, names: [] };
    if (slots) {
      var panel = findShop();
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

  // shortcut: a trial. The shop's cards are updated late, so this writes what other parts of the interface say about your
  // items; once a real match shows which one is reliable, report() should use it and this should go.
  var lastProbe = {};
  var probes = 0;
  var probe = function () {
    if (probes++ % 5) return;
    var top = root;
    while (top.GetParent()) top = top.GetParent();
    var write = function (from, panels, variables) {
      var found = panels.slice(0, 40).map(function (panel) {
        return variables.map(function (variable) {
          var text = String($.Localize("{s:" + variable + "}", panel));
          return text.indexOf("{") < 0 ? text : "";
        }).join("|");
      });
      var line = JSON.stringify({ from: from, count: panels.length, found: found });
      if (line !== lastProbe[from]) $.Msg("[DLH-PROBE] " + line);
      lastProbe[from] = line;
    };
    var inside = function (id, name) {
      var panel = top.FindChildTraverse(id);
      return panel ? panel.FindChildrenWithClassTraverse(name) : [];
    };
    write("slots", root.FindChildrenWithClassTraverse("hasAbility"), ["mod_name", "ability_name", "modName"]);
    write("hud", inside("hud_abilities", "ability_container"), ["ability_name", "mod_name"]);
    write("recent", inside("CitadelHudHeroShop", "recentPurchase"), ["recent_mod_name", "time_purchased"]);
    // The same item has a card in each list: perhaps only the list on screen is up to date.
    ["ShopModsSelectedBuild", "ShopModsFiltered", "ShopModsRecommended"].forEach(function (id) {
      write(id, inside(id, "owned"), ["mod_name"]);
    });
  };

  var tick = function () {
    if (!root || !root.IsValid()) return;
    try {
      var at = where();
      if (at === "mine") report();
      // Several copies of this script run: one is enough for the damage and the choices.
      if (at !== "other" && root.id === "ModPurchasedPanelUniversal") {
        reportDamage(at === "wait");
        reportDraft(); // even when dead: you choose between two rounds
        if (at === "mine") probe(); // last: if it fails, the rest is already written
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
