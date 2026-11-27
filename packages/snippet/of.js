/*!
 * OpenFrame snippet v0.2.0
 *
 * Install:  <script async src="https://YOUR-OPENFRAME-HOST/of.js" data-site="YOUR_SITE_ID"></script>
 *
 * Rule 1: fail open. The original page is always the default. Nothing here blocks rendering,
 *         and any failure (network, server, bug) leaves the original page untouched.
 * Rule 2: no code from the server. Variants are structured ops; this file builds the DOM changes.
 * Rule 3: only count what was really shown. An exposure is recorded only after the server has
 *         confirmed the experiment is live, and only if the variant was applied in time.
 *
 * Options (attributes on the script tag):
 *   data-antiflicker="on"    while the page is still loading, hide only the elements a variant
 *                            changes, for at most 300 ms. Off by default until measured.
 *   data-deadline="1000"     ms after navigation start; a config that is ready later is ignored
 *                            for this page view (the visitor sees the original and isn't counted)
 * Preview a variant without recording data: ?of_force=<experimentId>:<variantId>
 * Turn tracking off (e.g. before consent): window.openframeConsent = false
 */
(function () {
  "use strict";
  var script = document.currentScript;
  var site = script && script.getAttribute("data-site");
  if (!site || window.OpenFrame) return;

  // Generated from packages/core (experiments.ts). Checked by packages/core/test/snippet-sync.test.ts.
  var RULES = /*rules:start*/{"attrs":["href","title","aria-label","alt","class"],"styleProps":["color","background-color","font-size","font-weight","font-style","line-height","letter-spacing","text-align","text-decoration","text-transform","padding","padding-top","padding-right","padding-bottom","padding-left","margin","margin-top","margin-right","margin-bottom","margin-left","border","border-color","border-width","border-style","border-radius","box-shadow","max-width"],"tags":["span","p","strong","em","small","b","i","a","button","div","li","h2","h3","h4"],"safeHref":"^(\\/(?!\\/)|#|\\?|https:\\/\\/)[^\\s\\u0000-\\u001f]*$","safeClass":"^[a-zA-Z0-9_ -]{0,200}$","safeCss":"^(?!.*!)(?:[#a-zA-Z0-9.,%\\s-]|(?:rgba?|hsla?)\\([0-9.,%\\s]+\\))+$"}/*rules:end*/;

  var base = new URL(script.src, location.href).origin;
  var antiFlicker = script.getAttribute("data-antiflicker") === "on";
  var DEADLINE_MS = Number(script.getAttribute("data-deadline")) || 1000;
  var HIDE_MAX_MS = 300;
  var CACHE_TTL_MS = 10 * 60 * 1000;
  var CONFIG_TIMEOUT_MS = 5000;
  var MAX_REAPPLIES = 10;         // per op and page view; more means the site is fighting us
  var OBSERVE_WINDOW_MS = 15000;  // re-apply after re-renders only this long after load or a route change
  var DEBOUNCE_MS = 50;
  var FLUSH_MS = 1500;
  var MAX_ERRORS = 5;

  var SAFE_HREF = new RegExp(RULES.safeHref);
  var SAFE_CLASS = new RegExp(RULES.safeClass);
  var SAFE_CSS = new RegExp(RULES.safeCss);
  function has(list, v) { return list.indexOf(v) !== -1; }

  var debug = { source: null, decision: null, applied: [], reverted: [], conflicts: [], reapplies: 0, errors: [] };

  // ---- storage (can throw in private mode) ---------------------------------
  function readStore(store, key) { try { return store.getItem(key); } catch (e) { return null; } }
  function writeStore(store, key, value) { try { store.setItem(key, value); } catch (e) { /* ignore */ } }

  function visitorId() {
    var id = readStore(localStorage, "of_vid");
    if (!id || !/^[a-zA-Z0-9-]{8,64}$/.test(id)) {
      id = (window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : "v" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
      writeStore(localStorage, "of_vid", id);
    }
    return id;
  }
  var vid = visitorId();

  var forceParam = new URLSearchParams(location.search).get("of_force");
  if (forceParam) writeStore(sessionStorage, "of_force", forceParam);
  var forced = {};
  (readStore(sessionStorage, "of_force") || "").split(",").forEach(function (pair) {
    var parts = pair.split(":");
    if (parts.length === 2) forced[parts[0]] = parts[1];
  });
  var previewMode = Object.keys(forced).length > 0;

  // ---- bucketing (FNV-1a, 32-bit) -------------------------------------------
  function hash01(str) {
    var h = 0x811c9dc5;
    for (var i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
    return (h >>> 0) / 4294967296;
  }
  function assign(exp) {
    for (var f = 0; f < exp.variants.length; f++) if (exp.variants[f].id === forced[exp.id]) return exp.variants[f];
    var total = 0;
    exp.variants.forEach(function (v) { total += v.weight; });
    var r = hash01(vid + ":" + exp.id) * total;
    for (var i = 0; i < exp.variants.length; i++) { r -= exp.variants[i].weight; if (r < 0) return exp.variants[i]; }
    return exp.variants[exp.variants.length - 1];
  }
  function pathMatches(pattern, path) {
    if (pattern.charAt(pattern.length - 1) === "*") return path.indexOf(pattern.slice(0, -1)) === 0;
    return path === pattern || (pattern.charAt(pattern.length - 1) === "/" && path === pattern + "index.html");
  }

  // ---- events: held until the server confirms the config ---------------------
  var confirmed = null; // map of experiment id -> definition JSON, once the fresh config arrived
  var held = [];
  var queue = [];
  var flushTimer = null;
  function tracking() { return !previewMode && window.openframeConsent !== false; }
  function track(evt) {
    if (!tracking()) return;
    evt.ts = Date.now();
    evt.url = location.pathname;
    if (!confirmed) { held.push(evt); return; }
    if (evt.exp && !confirmed[evt.exp]) return;
    queue.push(evt);
    if (!flushTimer) flushTimer = setTimeout(flush, FLUSH_MS);
  }
  function release() {
    var events = held;
    held = [];
    events.forEach(function (evt) {
      if (evt.exp && !confirmed[evt.exp]) return;
      queue.push(evt);
    });
    if (queue.length && !flushTimer) flushTimer = setTimeout(flush, FLUSH_MS);
  }
  function flush() {
    clearTimeout(flushTimer);
    flushTimer = null;
    if (!queue.length) return;
    var body = JSON.stringify({ site: site, vid: vid, events: queue.splice(0, 50) });
    var url = base + "/v1/collect";
    var sent = false;
    try { sent = navigator.sendBeacon && navigator.sendBeacon(url, new Blob([body], { type: "text/plain" })); } catch (e) { sent = false; }
    if (!sent) {
      try { fetch(url, { method: "POST", body: body, keepalive: true, credentials: "omit", headers: { "Content-Type": "text/plain" } }); } catch (e) { /* drop */ }
    }
    if (queue.length) flushTimer = setTimeout(flush, 0);
  }
  addEventListener("pagehide", flush);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "hidden") flush(); });

  // ---- ops -------------------------------------------------------------------
  // Each applied op keeps an undo list so an experiment can be switched off mid-page-view.
  var appliedValues = new WeakMap(); // element -> { key: value the browser reported after we set it }

  function remember(el, key, value) {
    var m = appliedValues.get(el);
    if (!m) { m = {}; appliedValues.set(el, m); }
    m[key] = value;
  }
  function recalled(el, key) {
    var m = appliedValues.get(el);
    return m ? m[key] : undefined;
  }

  function opAllowed(op) {
    switch (op.op) {
      case "setText": return typeof op.text === "string";
      case "setAttr": return has(RULES.attrs, op.name) && attrValueOk(op.name, op.value);
      case "setStyle": return stylesOk(op.styles);
      case "hide": return true;
      case "createElement":
        if (!has(RULES.tags, op.tag) || !has(["beforebegin", "afterbegin", "beforeend", "afterend"], op.position)) return false;
        for (var name in op.attrs || {}) if (!has(RULES.attrs, name) || !attrValueOk(name, op.attrs[name])) return false;
        return !op.styles || stylesOk(op.styles);
      default: return false;
    }
  }
  function attrValueOk(name, value) {
    if (typeof value !== "string") return false;
    if (name === "href") return SAFE_HREF.test(value);
    if (name === "class") return SAFE_CLASS.test(value);
    return value.length <= 300 && !/[\u0000-\u001f]/.test(value);
  }
  function stylesOk(styles) {
    var n = 0;
    for (var p in styles) { n++; if (!has(RULES.styleProps, p) || !SAFE_CSS.test(String(styles[p]))) return false; }
    return n > 0;
  }

  /** Applies one op. Returns the number of elements it actually changed, or -1 if nothing matched. */
  function applyOp(op, key, undo) {
    var changed = 0;
    if (op.op === "createElement") {
      var anchor = document.querySelector(op.selector);
      if (!anchor) return -1;
      if (document.querySelector('[data-of-op="' + key + '"]')) return 0;
      var el = document.createElement(op.tag);
      el.textContent = op.text;
      for (var a in op.attrs || {}) el.setAttribute(a, op.attrs[a]);
      if (op.tag === "button") el.setAttribute("type", "button");
      for (var s in op.styles || {}) el.style.setProperty(s, op.styles[s], "important");
      el.setAttribute("data-of-op", key);
      anchor.insertAdjacentElement(op.position, el);
      undo.push(function () { if (el.parentNode) el.parentNode.removeChild(el); });
      return 1;
    }
    var nodes = document.querySelectorAll(op.selector);
    if (!nodes.length) return -1;
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      if (node.closest && node.closest("[data-of-op]")) continue;
      if (op.op === "setText") {
        if (node.textContent === op.text) continue;
        if (recalled(node, key) === undefined) {
          var originals = Array.prototype.slice.call(node.childNodes);
          undo.push(restoreChildren(node, originals));
        }
        node.textContent = op.text;
        remember(node, key, true);
      } else if (op.op === "setAttr") {
        if (node.getAttribute(op.name) === op.value) continue;
        if (recalled(node, key) === undefined) undo.push(restoreAttr(node, op.name));
        node.setAttribute(op.name, op.value);
        remember(node, key, true);
      } else if (op.op === "setStyle" || op.op === "hide") {
        var styles = op.op === "hide" ? { display: "none" } : op.styles;
        var did = false;
        for (var prop in styles) {
          var k = key + "|" + prop;
          var current = node.style.getPropertyValue(prop) + "!" + node.style.getPropertyPriority(prop);
          if (recalled(node, k) !== undefined && recalled(node, k) === current) continue;
          if (recalled(node, k) === undefined) undo.push(restoreStyle(node, prop));
          node.style.setProperty(prop, styles[prop], "important");
          remember(node, k, node.style.getPropertyValue(prop) + "!" + node.style.getPropertyPriority(prop));
          did = true;
        }
        if (!did) continue;
      }
      changed++;
    }
    return changed;
  }
  function restoreChildren(node, originals) {
    return function () {
      while (node.firstChild) node.removeChild(node.firstChild);
      originals.forEach(function (c) { node.appendChild(c); });
    };
  }
  function restoreAttr(node, name) {
    var had = node.hasAttribute(name);
    var value = node.getAttribute(name);
    return function () { if (had) node.setAttribute(name, value); else node.removeAttribute(name); };
  }
  function restoreStyle(node, prop) {
    var value = node.style.getPropertyValue(prop);
    var priority = node.style.getPropertyPriority(prop);
    return function () {
      if (value) node.style.setProperty(prop, value, priority);
      else node.style.removeProperty(prop);
    };
  }

  // ---- running experiments -----------------------------------------------------
  var running = []; // { exp, variant, def, undo, reapplies, stopped, firstApplied }
  var allAssignments = [];

  function runEntry(entry, firstTime) {
    if (entry.stopped) return;
    var ops = entry.variant.ops || [];
    for (var i = 0; i < ops.length; i++) {
      var op = ops[i];
      var key = entry.exp.id + "-" + entry.variant.id + "-" + i;
      var result;
      if (!opAllowed(op)) { if (firstTime) problem(entry, "op " + i + " rejected by runtime rules"); continue; }
      try { result = applyOp(op, key, entry.undo); } catch (e) { if (firstTime) problem(entry, "op " + i + ": " + (e && e.message)); continue; }
      if (result === -1 && firstTime && !entry.lateDom) problem(entry, "op " + i + ": selector matched nothing");
      if (!firstTime && result > 0) {
        entry.reapplies++;
        debug.reapplies++;
        if (entry.reapplies > MAX_REAPPLIES) {
          entry.stopped = true;
          debug.conflicts.push(entry.exp.id);
          track({ type: "error", exp: entry.exp.id, variant: entry.variant.id, detail: "conflict: the page keeps undoing the variant; stopped re-applying" });
          return;
        }
      }
    }
  }
  function problem(entry, detail) {
    debug.errors.push(entry.exp.id + ": " + detail);
    track({ type: "error", exp: entry.exp.id, variant: entry.variant.id, detail: detail.slice(0, 300) });
  }

  function revert(entry, reason) {
    entry.stopped = true;
    for (var i = entry.undo.length - 1; i >= 0; i--) { try { entry.undo[i](); } catch (e) { /* ignore */ } }
    entry.undo = [];
    debug.reverted.push(entry.exp.id + " (" + reason + ")");
  }

  // ---- anti-flicker: only the target elements, only briefly ------------------------
  var hideStyle = null;
  function hideTargets(entries) {
    if (!antiFlicker || document.readyState !== "loading") return;
    var selectors = [];
    entries.forEach(function (e) {
      (e.variant.ops || []).forEach(function (op) { if (op.op !== "createElement") selectors.push(op.selector); });
    });
    if (!selectors.length) return;
    hideStyle = document.createElement("style");
    hideStyle.setAttribute("data-of", "antiflicker");
    hideStyle.textContent = selectors.join(",") + "{opacity:0!important}";
    try { (document.head || document.documentElement).appendChild(hideStyle); } catch (e) { hideStyle = null; return; }
    setTimeout(unhide, HIDE_MAX_MS);
  }
  function unhide() {
    if (hideStyle && hideStyle.parentNode) hideStyle.parentNode.removeChild(hideStyle);
    hideStyle = null;
  }

  // ---- bounded re-apply after re-renders --------------------------------------------
  var observer = null;
  var observeUntil = 0;
  var debounceTimer = null;
  var applying = false;

  function withApplying(fn) {
    applying = true;
    try { fn(); } finally {
      if (observer) observer.takeRecords(); // drop the mutations we just caused
      applying = false;
    }
  }
  function openObserveWindow() {
    if (!window.MutationObserver || !document.body) return;
    if (!running.some(function (e) { return !e.stopped && e.variant.ops && e.variant.ops.length; })) return;
    observeUntil = Date.now() + OBSERVE_WINDOW_MS;
    if (!observer) {
      observer = new MutationObserver(function (records) {
        if (applying) return;
        var relevant = records.some(function (r) {
          var t = r.target.nodeType === 1 ? r.target : r.target.parentElement;
          return !(t && t.closest && t.closest("[data-of-op]"));
        });
        if (!relevant) return;
        if (Date.now() > observeUntil) { stopObserving(); return; }
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(function () {
          withApplying(function () { running.forEach(function (e) { runEntry(e, false); }); });
        }, DEBOUNCE_MS);
      });
      observer.observe(document.body, { childList: true, subtree: true, characterData: true });
    }
    setTimeout(function () { if (Date.now() >= observeUntil) stopObserving(); }, OBSERVE_WINDOW_MS + 10);
  }
  function stopObserving() {
    if (observer) observer.disconnect();
    observer = null;
    clearTimeout(debounceTimer);
  }

  // ---- page views (initial load and single-page-app route changes) ---------------------
  var configForRun = null;

  function startPageView() {
    var path = location.pathname;
    var entries = [];
    allAssignments.forEach(function (a) {
      if (!a.exp.pages.some(function (p) { return pathMatches(p, path); })) return;
      entries.push({ exp: a.exp, variant: a.variant, def: a.def, undo: [], reapplies: 0, stopped: false });
    });
    return entries;
  }

  function applyEntries(entries) {
    if (!entries.length && !running.length) debug.decision = "no experiment on this page";
    withApplying(function () {
      entries.forEach(function (e) {
        runEntry(e, true);
        running.push(e);
        debug.applied.push(e.exp.id + ":" + e.variant.id);
        track({ type: "exposure", exp: e.exp.id, variant: e.variant.id });
      });
    });
    unhide();
    openObserveWindow();
  }

  function begin(config, source) {
    configForRun = config;
    debug.source = source;
    allAssignments = (config.experiments || []).map(function (exp) {
      return { exp: exp, variant: assign(exp), def: JSON.stringify(exp) };
    });
    var entries = startPageView();
    hideTargets(entries);
    whenReady(function () {
      if (performance.now() > DEADLINE_MS && !hideStyle) {
        debug.decision = "page was ready after the deadline; showing the original page";
        allAssignments = [];
        return;
      }
      applyEntries(entries);
      bindGoals();
    });
  }

  function onRouteChange() {
    if (!configForRun) return;
    var path = location.pathname;
    running.forEach(function (e) {
      if (!e.stopped && !e.exp.pages.some(function (p) { return pathMatches(p, path); })) revert(e, "left page");
    });
    running = running.filter(function (e) { return !e.stopped; });
    var activeIds = running.map(function (e) { return e.exp.id; });
    var entries = startPageView().filter(function (e) { return activeIds.indexOf(e.exp.id) === -1; });
    entries.forEach(function (e) { e.lateDom = true; });
    // Frameworks render the new route after pushState; the observe window catches that.
    applyEntries(entries);
    pageviewGoals();
  }
  ["pushState", "replaceState"].forEach(function (name) {
    var original = history[name];
    if (typeof original !== "function") return;
    history[name] = function () {
      var before = location.pathname;
      var result = original.apply(this, arguments);
      if (location.pathname !== before) setTimeout(onRouteChange, 0);
      return result;
    };
  });
  addEventListener("popstate", function () { setTimeout(onRouteChange, 0); });

  function whenReady(fn) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
    else fn();
  }

  // ---- goals ------------------------------------------------------------------------
  var goalsBound = false;
  function pageviewGoals() {
    allAssignments.forEach(function (a) {
      a.exp.goals.forEach(function (g) {
        if (g.type === "pageview" && pathMatches(g.path, location.pathname)) {
          track({ type: "goal", exp: a.exp.id, variant: a.variant.id, goal: g.id });
        }
      });
    });
  }
  function bindGoals() {
    if (goalsBound) return;
    goalsBound = true;
    pageviewGoals();
    function onEvent(kind) {
      return function (e) {
        var hit = false;
        allAssignments.forEach(function (a) {
          a.exp.goals.forEach(function (g) {
            if (g.type !== kind) return;
            try {
              if (e.target && e.target.closest && e.target.closest(g.selector)) {
                track({ type: "goal", exp: a.exp.id, variant: a.variant.id, goal: g.id });
                hit = true;
              }
            } catch (err) { /* invalid selector */ }
          });
        });
        if (hit && confirmed) flush(); // the click may navigate away
      };
    }
    document.addEventListener("click", onEvent("click"), true);
    document.addEventListener("submit", onEvent("submit"), true);
  }

  var errorsSent = 0;
  addEventListener("error", function (e) {
    if (errorsSent >= MAX_ERRORS || !running.length) return;
    errorsSent++;
    var msg = String((e && e.message) || "error").slice(0, 200);
    running.forEach(function (r) { track({ type: "error", exp: r.exp.id, variant: r.variant.id, detail: "page error: " + msg }); });
  });

  // ---- config: cache first, then confirm with the server ------------------------------------
  var cacheKey = "of_cfg:" + site;
  function readCache() {
    try {
      var c = JSON.parse(readStore(localStorage, cacheKey) || "null");
      if (c && c.cfg && Date.now() - c.at < CACHE_TTL_MS) return c.cfg;
    } catch (e) { /* ignore */ }
    return null;
  }

  function onFreshConfig(cfg) {
    writeStore(localStorage, cacheKey, JSON.stringify({ at: Date.now(), cfg: cfg }));
    var fresh = {};
    (cfg.experiments || []).forEach(function (exp) { fresh[exp.id] = JSON.stringify(exp); });
    if (configForRun) {
      // Started from the cache: switch off anything the server no longer serves unchanged.
      running.forEach(function (e) { if (!e.stopped && fresh[e.exp.id] !== e.def) revert(e, "not live on server"); });
      running = running.filter(function (e) { return !e.stopped; });
      confirmed = {};
      allAssignments.forEach(function (a) { if (fresh[a.exp.id] === a.def) confirmed[a.exp.id] = true; });
      allAssignments = allAssignments.filter(function (a) { return confirmed[a.exp.id]; });
      if (!running.length) stopObserving();
    } else if (performance.now() <= DEADLINE_MS) {
      confirmed = {};
      Object.keys(fresh).forEach(function (id) { confirmed[id] = true; });
      begin(cfg, "network");
    } else {
      debug.decision = "config arrived after the deadline; showing the original page";
      confirmed = {};
    }
    release();
  }

  function safely(fn) {
    return function () {
      try { return fn.apply(this, arguments); } catch (e) {
        unhide();
        debug.errors.push("runtime: " + (e && e.message));
      }
    };
  }

  window.OpenFrame = {
    version: "0.2.0",
    preview: previewMode,
    assignments: function () { return allAssignments.map(function (a) { return { experiment: a.exp.id, variant: a.variant.id }; }); },
    debug: function () { return JSON.parse(JSON.stringify(debug)); },
    stop: function () { running.forEach(function (e) { revert(e, "stopped by page"); }); running = []; stopObserving(); },
  };

  safely(function () {
    var cached = readCache();
    if (cached && performance.now() <= DEADLINE_MS) begin(cached, "cache");
  })();

  var controller = window.AbortController ? new AbortController() : null;
  var abortTimer = setTimeout(function () { if (controller) controller.abort(); }, CONFIG_TIMEOUT_MS);
  fetch(base + "/v1/config?site=" + encodeURIComponent(site), {
    credentials: "omit",
    cache: "no-store",
    signal: controller ? controller.signal : undefined,
  })
    .then(function (r) { if (!r.ok) throw new Error("config " + r.status); return r.json(); })
    .then(safely(onFreshConfig))
    .catch(function () {
      // Server unreachable: keep whatever the page shows, record nothing unconfirmed.
      clearTimeout(abortTimer);
      unhide();
      held = [];
      running.forEach(function (e) { revert(e, "server unreachable"); });
      running = [];
      allAssignments = [];
      stopObserving();
      if (!debug.decision) debug.decision = "config unavailable; original page";
    })
    .then(function () { clearTimeout(abortTimer); });
})();
