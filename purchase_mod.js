"use strict";

// Writes the items YOU own and the damage YOU take to the console, as the interface already shows them.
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

  var tick = function () {
    if (!root || !root.IsValid()) return;
    try {
      var at = where();
      if (at === "mine") report();
      // Several copies of this script run: one is enough for the damage.
      if (at !== "other" && root.id === "ModPurchasedPanelUniversal") reportDamage(at === "wait");
      if (at === "other" && ++foreign > 10) return; // another player's panel: stop
    } catch (error) {
      if (String(error) !== failure) $.Msg("[DLH-ERROR] " + error);
      failure = String(error);
    }
    $.Schedule(1, tick);
  };
  $.Schedule(1, tick);
})();
