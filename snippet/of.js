/*!
 * OpenFrame snippet v0.4.0
 *
 * Install:  <script async src="https://YOUR-OPENFRAME-HOST/of.js" data-site="YOUR_SITE_ID"></script>
 *
 * Runtime flow
 *  1. The page loads. The original website stays visible and working; nothing here blocks it.
 *  2. A valid cached config (younger than 60 s) is used immediately, with no network call.
 *     Without one, the config is fetched once; if it isn't ready within 1 s of navigation start,
 *     this page view shows the original page and records nothing.
 *  3. Each visitor is assigned once per experiment and keeps that variant (sticky), even when the
 *     traffic split changes later. The assignment remembers its allocation epoch and probability.
 *  4. Only validated operations are applied, each with an undo record.
 *  5. The config is refreshed in the background when it expires. An experiment that is no longer
 *     live is undone on the open page.
 *  6. Applied changes (approved changes that are now part of the site) are applied for every
 *     visitor on their pages, also where experiments are off (openframeDisabled), so OpenFrame's own
 *     agents see the site as visitors do. Removed ones are undone. window.openframeApplied turns true
 *     once this page's applied changes are in place (or none could be loaded).
 *
 * The server decides which events count: every event carries the config version it was applied
 * under, and the server keeps it only if that version was live.
 *
 * Options (attributes on the script tag):
 *   data-deadline="1000"     ms after navigation start for a fetched config to still be used
 *   data-cache-ttl="60"      seconds a cached config stays valid
 *   data-antiflicker="on"    while the page is still loading, hide only the elements a variant
 *                            changes, for at most 300 ms. Off by default until measured.
 * Preview a variant without recording data: ?of_force=<experimentId>:<variantId>
 * Turn tracking off (e.g. before consent): window.openframeConsent = false
 * Turn experiments and events off on a page: window.openframeDisabled = true (applied changes stay:
 * they are part of the site)
 */
(function () {
  "use strict";
  var script = document.currentScript;
  var site = script && script.getAttribute("data-site");

  // Generated from openframe/schemas/ops.py. Checked by tests/unit/test_snippet_sync.py.
  var RULES = /*rules:start*/{"attrs":["href","title","aria-label","alt","class"],"styleProps":["color","background-color","font-size","font-weight","font-style","line-height","letter-spacing","text-align","text-decoration","text-transform","padding","padding-top","padding-right","padding-bottom","padding-left","margin","margin-top","margin-right","margin-bottom","margin-left","border","border-color","border-width","border-style","border-radius","box-shadow","max-width","display","width","min-width","min-height","gap"],"tags":["span","p","strong","em","small","b","i","a","button","div","li","h2","h3","h4"],"safeHref":"^(\\/(?!\\/)|#|\\?|https:\\/\\/)[^\\s\\u0000-\\u001f]*$","safeClass":"^[a-zA-Z0-9_ -]{0,200}$","safeCss":"^(?!.*!)(?:[#a-zA-Z0-9.,%\\s-]|(?:rgba?|hsla?)\\([0-9.,%\\s]+\\))+$","styleValues":{"display":"^(block|inline-block|flex|inline-flex|none)$","width":"^(auto|0|\\d+(\\.\\d+)?(px|%|rem|em|vw|vh))$","min-width":"^(auto|0|\\d+(\\.\\d+)?(px|%|rem|em|vw|vh))$","min-height":"^(auto|0|\\d+(\\.\\d+)?(px|%|rem|em|vw|vh))$","gap":"^(auto|0|\\d+(\\.\\d+)?(px|%|rem|em|vw|vh))$"}}/*rules:end*/;

  // There is no script tag when the QA Guard injects this file for a preview.
  function attr(name) { return script ? script.getAttribute(name) : null; }
  var antiFlicker = attr("data-antiflicker") === "on";
  var DEADLINE_MS = Number(attr("data-deadline")) || 1000;
  var CACHE_TTL_MS = (Number(attr("data-cache-ttl")) || 60) * 1000;
  var HIDE_MAX_MS = 300;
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

  var debug = { source: null, decision: null, applied: [], reverted: [], conflicts: [], reapplies: 0, refreshes: 0, errors: [] };

  // ---- operations --------------------------------------------------------------------------
  var appliedValues = new WeakMap(); // element -> { key: value the browser reported after we set it }
  function remember(el, key, value) {
    var m = appliedValues.get(el);
    if (!m) { m = {}; appliedValues.set(el, m); }
    m[key] = value;
  }
  function recalled(el, key) { var m = appliedValues.get(el); return m ? m[key] : undefined; }

  function attrValueOk(name, value) {
    if (typeof value !== "string") return false;
    if (name === "href") return SAFE_HREF.test(value);
    if (name === "class") return SAFE_CLASS.test(value);
    return value.length <= 300 && !/[\u0000-\u001f]/.test(value);
  }
  function stylesOk(styles) {
    var n = 0;
    for (var p in styles) {
      n++;
      var value = String(styles[p]);
      if (!has(RULES.styleProps, p) || !SAFE_CSS.test(value)) return false;
      // Layout properties take only specific values (e.g. display: block/flex/none, plain lengths).
      var only = RULES.styleValues && RULES.styleValues[p];
      if (only && !new RegExp(only).test(value.trim())) return false;
    }
    return n > 0;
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

  /** Applies one op. Returns how many elements it changed, or -1 if nothing matched. */
  function applyOp(op, key, undo) {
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
    var changed = 0;
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      if (node.closest && node.closest("[data-of-op]")) continue;
      if (op.op === "setText") {
        if (node.textContent === op.text) continue;
        if (recalled(node, key) === undefined) undo.push(restoreChildren(node, Array.prototype.slice.call(node.childNodes)));
        node.textContent = op.text;
        remember(node, key, true);
      } else if (op.op === "setAttr") {
        if (node.getAttribute(op.name) === op.value) continue;
        if (recalled(node, key) === undefined) undo.push(restoreAttr(node, op.name));
        node.setAttribute(op.name, op.value);
        remember(node, key, true);
      } else {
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
    return function () { if (value) node.style.setProperty(prop, value, priority); else node.style.removeProperty(prop); };
  }

  // ---- preview (QA Guard): apply the given ops once, report each result, record nothing -------------
  // The QA Guard injects window.openframePreview = { ops: [...] } and this file before the page loads,
  // so a variant is previewed with exactly the code real visitors run.
  var preview = window.openframePreview;
  if (preview && !preview.started) {
    preview.started = true;
    var runPreview = function () {
      var undo = [];
      preview.results = (preview.ops || []).map(function (op, i) {
        if (!opAllowed(op)) return { index: i, ok: false, reason: "rejected by runtime rules" };
        try {
          var changed = applyOp(op, "preview-" + i, undo);
          return changed === -1 ? { index: i, ok: false, reason: "selector matched nothing" } : { index: i, ok: true, changed: changed };
        } catch (e) {
          return { index: i, ok: false, reason: String((e && e.message) || e) };
        }
      });
      preview.done = true;
    };
    // A preview shows the change on top of the site as it is live: wait for the page's own snippet
    // to put the applied changes in place first (at most 4 s).
    var startPreview = function () {
      if (!document.querySelector('script[data-site][src*="of.js"]') || window.openframeApplied) return runPreview();
      var waited = 0;
      var timer = setInterval(function () {
        waited += 50;
        if (window.openframeApplied || waited >= 4000) { clearInterval(timer); runPreview(); }
      }, 50);
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", startPreview);
    else startPreview();
    return;
  }

  // ---- applied changes: part of the site, for every visitor ------------------------------------------
  // They come with the same config as experiments, and the same cache: a valid cached config means no
  // network call. Where experiments are off (openframeDisabled), this part fetches the config itself.
  var syncApplied = null; // set below; called with each config the experiment code fetches
  if (site && !window.openframeAppliedStarted) {
    window.openframeAppliedStarted = true;
    runApplied();
  }
  function runApplied() {
    var origin = new URL(script.src, location.href).origin;
    var active = {}; // change id -> undo records
    var finished = false;
    function finish() {
      if (finished) return;
      finished = true;
      window.openframeApplied = true;
    }
    function ready(fn) {
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
      else fn();
    }
    function sync(list) {
      var path = location.pathname;
      var keep = {};
      (list || []).forEach(function (c) {
        if (!c || !c.id || !(c.pages || []).some(function (p) { return pathMatches(p, path); })) return;
        keep[c.id] = true;
        if (active[c.id]) return;
        var undo = [];
        (c.ops || []).forEach(function (op, i) {
          if (!opAllowed(op)) return;
          try { applyOp(op, "applied-" + c.id + "-" + i, undo); } catch (e) { /* the page stays as it is */ }
        });
        active[c.id] = undo;
      });
      Object.keys(active).forEach(function (id) {
        if (keep[id]) return;
        var undo = active[id];
        for (var i = undo.length - 1; i >= 0; i--) { try { undo[i](); } catch (e) { /* ignore */ } }
        delete active[id];
      });
    }
    syncApplied = function (cfg) {
      ready(function () { try { sync((cfg && cfg.applied) || []); } catch (e) { /* ignore */ } finish(); });
    };
    setTimeout(finish, 4000);
    var cached = null;
    try { cached = JSON.parse(localStorage.getItem("of_cfg:" + site) || "null"); } catch (e) { cached = null; }
    var age = cached && cached.cfg ? Date.now() - cached.at : Infinity;
    if (cached && cached.cfg) syncApplied(cached.cfg); // the last known list first, without waiting
    if (age >= 0 && age < CACHE_TTL_MS) return; // fresh: no network call
    if (!window.OpenFrame && window.openframeDisabled !== true) return; // the experiment code fetches it
    try {
      fetch(origin + "/v1/config?site=" + encodeURIComponent(site), { credentials: "omit", cache: "no-store" })
        .then(function (r) { if (!r.ok) throw new Error("config " + r.status); return r.json(); })
        .then(syncApplied, function () { ready(finish); });
    } catch (e) {
      finish();
    }
  }

  // OpenFrame's own crawler sets openframeDisabled, so audits always see the original page and
  // bots never count as visitors.
  if (!site || window.OpenFrame || window.openframeDisabled === true) return;

  var base = new URL(script.src, location.href).origin;

  // ---- storage (can throw in private mode) ------------------------------------------------
  function readStore(store, key) { try { return store.getItem(key); } catch (e) { return null; } }
  function writeStore(store, key, value) { try { store.setItem(key, value); } catch (e) { /* ignore */ } }
  function readJson(store, key) { try { return JSON.parse(readStore(store, key) || "null"); } catch (e) { return null; } }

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

  // ---- sticky assignment -------------------------------------------------------------------
  var ASSIGN_KEY = "of_asg:" + site;
  var stored = readJson(localStorage, ASSIGN_KEY) || {}; // expId -> { v, ep, p }

  function hash01(str) {
    var h = 0x811c9dc5;
    for (var i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
    return (h >>> 0) / 4294967296;
  }
  function findVariant(exp, id) {
    for (var i = 0; i < exp.variants.length; i++) if (exp.variants[i].id === id) return exp.variants[i];
    return null;
  }
  /** Returns { variant, ep, p }. A stored assignment wins over the current split. */
  function assign(exp) {
    if (forced[exp.id]) {
      var f = findVariant(exp, forced[exp.id]);
      if (f) return { variant: f, ep: exp.epoch, p: 1 };
    }
    var s = stored[exp.id];
    var kept = s && findVariant(exp, s.v);
    if (kept) return { variant: kept, ep: s.ep, p: s.p };
    var total = 0;
    exp.variants.forEach(function (v) { total += v.weight; });
    var r = hash01(vid + ":" + exp.id) * total;
    var chosen = exp.variants[exp.variants.length - 1];
    for (var i = 0; i < exp.variants.length; i++) { r -= exp.variants[i].weight; if (r < 0) { chosen = exp.variants[i]; break; } }
    return { variant: chosen, ep: exp.epoch, p: chosen.weight / total, fresh: true };
  }
  function persist(exp, a) {
    if (previewMode || !a.fresh) return;
    stored[exp.id] = { v: a.variant.id, ep: a.ep, p: a.p };
    writeStore(localStorage, ASSIGN_KEY, JSON.stringify(stored));
    a.fresh = false;
  }
  function pathMatches(pattern, path) {
    if (pattern.charAt(pattern.length - 1) === "*") return path.indexOf(pattern.slice(0, -1)) === 0;
    return path === pattern || (pattern.charAt(pattern.length - 1) === "/" && path === pattern + "index.html");
  }

  // ---- events ------------------------------------------------------------------------------
  var queue = [];
  var flushTimer = null;
  function tracking() { return !previewMode && window.openframeConsent !== false; }
  function track(entry, evt) {
    if (!tracking()) return;
    evt.exp = entry.exp.id;
    evt.variant = entry.variant.id;
    evt.cv = entry.exp.version;
    if (evt.type === "exposure") { evt.ep = entry.ep; evt.p = entry.p; }
    evt.ts = Date.now();
    evt.url = location.pathname;
    queue.push(evt);
    if (!flushTimer) flushTimer = setTimeout(flush, FLUSH_MS);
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

  // ---- running experiments -------------------------------------------------------------------
  var experiments = [];   // current config's experiments
  var running = [];       // { exp, variant, ep, p, undo, reapplies, stopped, lateDom }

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
          track(entry, { type: "error", detail: "conflict: the page keeps undoing the variant; stopped re-applying" });
          return;
        }
      }
    }
  }
  function problem(entry, detail) {
    debug.errors.push(entry.exp.id + ": " + detail);
    track(entry, { type: "error", detail: detail.slice(0, 300) });
  }
  function revert(entry, reason) {
    entry.stopped = true;
    for (var i = entry.undo.length - 1; i >= 0; i--) { try { entry.undo[i](); } catch (e) { /* ignore */ } }
    entry.undo = [];
    debug.reverted.push(entry.exp.id + " (" + reason + ")");
  }

  // ---- anti-flicker: only target elements, only briefly, opt-in ------------------------------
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

  // ---- bounded re-apply after re-renders -------------------------------------------------------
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

  // ---- page views ------------------------------------------------------------------------------
  var started = false;

  function entriesForPath(path) {
    var out = [];
    experiments.forEach(function (exp) {
      if (!exp.pages.some(function (p) { return pathMatches(p, path); })) return;
      var a = assign(exp);
      out.push({ exp: exp, variant: a.variant, ep: a.ep, p: a.p, assignment: a, undo: [], reapplies: 0, stopped: false });
    });
    return out;
  }

  function applyEntries(entries) {
    if (!entries.length && !running.length) debug.decision = "no experiment on this page";
    withApplying(function () {
      entries.forEach(function (e) {
        persist(e.exp, e.assignment);
        runEntry(e, true);
        running.push(e);
        debug.applied.push(e.exp.id + ":" + e.variant.id);
        track(e, { type: "exposure" });
      });
    });
    unhide();
    openObserveWindow();
  }

  function begin(config, source) {
    started = true;
    debug.source = source;
    experiments = config.experiments || [];
    var entries = entriesForPath(location.pathname);
    hideTargets(entries);
    whenReady(function () {
      if (performance.now() > DEADLINE_MS && !hideStyle && source === "network") {
        debug.decision = "page was ready after the deadline; showing the original page";
        experiments = [];
        return;
      }
      applyEntries(entries);
      bindGoals();
    });
  }

  function onRouteChange() {
    if (!started) return;
    var path = location.pathname;
    running.forEach(function (e) {
      if (!e.stopped && !e.exp.pages.some(function (p) { return pathMatches(p, path); })) revert(e, "left page");
    });
    running = running.filter(function (e) { return !e.stopped; });
    var activeIds = running.map(function (e) { return e.exp.id; });
    var entries = entriesForPath(path).filter(function (e) { return activeIds.indexOf(e.exp.id) === -1; });
    entries.forEach(function (e) { e.lateDom = true; }); // the new route renders after pushState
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

  // ---- goals: only for experiments this visitor was exposed to (has a stored assignment) ----------
  var goalsBound = false;
  function goalEntries() {
    var out = [];
    experiments.forEach(function (exp) {
      var s = stored[exp.id];
      var v = s && findVariant(exp, s.v);
      if (forced[exp.id]) v = findVariant(exp, forced[exp.id]);
      if (v) out.push({ exp: exp, variant: v });
    });
    return out;
  }
  function pageviewGoals() {
    goalEntries().forEach(function (entry) {
      entry.exp.goals.forEach(function (g) {
        if (g.type === "pageview" && pathMatches(g.path, location.pathname)) track(entry, { type: "goal", goal: g.id });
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
        goalEntries().forEach(function (entry) {
          entry.exp.goals.forEach(function (g) {
            if (g.type !== kind) return;
            try {
              if (e.target && e.target.closest && e.target.closest(g.selector)) { track(entry, { type: "goal", goal: g.id }); hit = true; }
            } catch (err) { /* invalid selector */ }
          });
        });
        if (hit) flush(); // the click may navigate away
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
    running.forEach(function (r) { track(r, { type: "error", detail: "page error: " + msg }); });
  });

  // ---- config: cache first, background refresh when it expires -----------------------------------
  var CACHE_KEY = "of_cfg:" + site;
  var refreshTimer = null;

  function fetchConfig() {
    var controller = window.AbortController ? new AbortController() : null;
    var timer = setTimeout(function () { if (controller) controller.abort(); }, CONFIG_TIMEOUT_MS);
    return fetch(base + "/v1/config?site=" + encodeURIComponent(site), {
      credentials: "omit",
      cache: "no-store",
      signal: controller ? controller.signal : undefined,
    })
      .then(function (r) { clearTimeout(timer); if (!r.ok) throw new Error("config " + r.status); return r.json(); })
      .then(function (cfg) {
        writeStore(localStorage, CACHE_KEY, JSON.stringify({ at: Date.now(), cfg: cfg }));
        if (syncApplied) syncApplied(cfg); // applied changes apply whether or not the deadline was met
        return cfg;
      }, function (err) { clearTimeout(timer); throw err; });
  }

  function scheduleRefresh(inMs) {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(function () {
      fetchConfig().then(safely(reconcile), function () { scheduleRefresh(CACHE_TTL_MS); });
    }, Math.max(inMs, 1000));
  }

  /** A background refresh: undo anything that is no longer live in the same version. */
  function reconcile(cfg) {
    debug.refreshes++;
    var live = {};
    (cfg.experiments || []).forEach(function (exp) { live[exp.id] = exp.version; });
    running.forEach(function (e) { if (!e.stopped && live[e.exp.id] !== e.exp.version) revert(e, "no longer live"); });
    running = running.filter(function (e) { return !e.stopped; });
    if (!running.length) stopObserving();
    experiments = experiments.filter(function (exp) { return live[exp.id] === exp.version; });
    scheduleRefresh(CACHE_TTL_MS);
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
    version: "0.4.0",
    preview: previewMode,
    assignments: function () {
      return running.map(function (e) { return { experiment: e.exp.id, variant: e.variant.id, epoch: e.ep, probability: e.p }; });
    },
    debug: function () { return JSON.parse(JSON.stringify(debug)); },
    stop: function () { running.forEach(function (e) { revert(e, "stopped by page"); }); running = []; stopObserving(); },
  };

  safely(function () {
    var cached = readJson(localStorage, CACHE_KEY);
    var age = cached && cached.cfg ? Date.now() - cached.at : Infinity;
    if (age >= 0 && age < CACHE_TTL_MS) {
      begin(cached.cfg, "cache");
      scheduleRefresh(CACHE_TTL_MS - age);
      return;
    }
    fetchConfig().then(safely(function (cfg) {
      if (performance.now() <= DEADLINE_MS) begin(cfg, "network");
      else debug.decision = "config arrived after the deadline; showing the original page";
      scheduleRefresh(CACHE_TTL_MS);
    }), function () {
      unhide();
      debug.decision = "config unavailable; original page";
      window.openframeApplied = true; // nothing more will arrive on this page view
    });
  })();
})();
