// Runs inside the crawled page. Measures the page with code, so the Auditor's evidence can be checked.
// Returns { metrics, elements, text }. Coordinates are document pixels, which equal screenshot pixels
// because screenshots start at the top of the page with a device scale factor of 1.
(maxElements) => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  function visible(el) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0.05;
  }

  function cssEscape(v) { return window.CSS && CSS.escape ? CSS.escape(v) : v.replace(/[^a-zA-Z0-9_-]/g, "\\$&"); }

  // A selector that matches exactly this element, preferring ids.
  function selectorFor(el) {
    if (el.id && document.querySelectorAll("#" + cssEscape(el.id)).length === 1) return "#" + cssEscape(el.id);
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement) {
      if (node.id && document.querySelectorAll("#" + cssEscape(node.id)).length === 1) {
        parts.unshift("#" + cssEscape(node.id));
        break;
      }
      let part = node.tagName.toLowerCase();
      const parent = node.parentElement;
      if (parent) {
        const same = Array.prototype.filter.call(parent.children, (c) => c.tagName === node.tagName);
        if (same.length > 1) part += ":nth-of-type(" + (same.indexOf(node) + 1) + ")";
      }
      parts.unshift(part);
      node = parent;
    }
    return parts.join(" > ");
  }

  function parseColor(c) {
    const m = c && c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(",").map((x) => parseFloat(x));
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }
  function backgroundOf(el) {
    let node = el;
    while (node && node.nodeType === 1) {
      const c = parseColor(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0.5) return c;
      node = node.parentElement;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }
  function luminance(c) {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  }
  function contrast(el) {
    const fg = parseColor(getComputedStyle(el).color);
    if (!fg) return null;
    const a = luminance(fg) + 0.05;
    const b = luminance(backgroundOf(el)) + 0.05;
    return Math.round((Math.max(a, b) / Math.min(a, b)) * 100) / 100;
  }

  function box(el) {
    const r = el.getBoundingClientRect();
    return [Math.round(r.left + scrollX), Math.round(r.top + scrollY), Math.round(r.width), Math.round(r.height)];
  }

  function looksLikeButton(el) {
    const tag = el.tagName.toLowerCase();
    if (tag === "button" || el.getAttribute("role") === "button") return true;
    if (tag === "input") return ["submit", "button"].indexOf((el.type || "").toLowerCase()) !== -1;
    if (tag !== "a") return false;
    const s = getComputedStyle(el);
    const bg = parseColor(s.backgroundColor);
    const bordered = parseFloat(s.borderTopWidth) > 0 && s.borderTopStyle !== "none";
    const padded = parseFloat(s.paddingTop) + parseFloat(s.paddingBottom) >= 8;
    return padded && ((bg && bg.a > 0.5) || bordered);
  }

  const interactive = Array.from(document.querySelectorAll("a[href], button, input, select, textarea, [role=button]")).filter(visible);
  const ctas = interactive.filter(looksLikeButton);
  const aboveFold = (el) => el.getBoundingClientRect().top + scrollY < vh;
  const foldCtas = ctas.filter(aboveFold);
  const areas = foldCtas.map((el) => { const b = box(el); return b[2] * b[3]; }).sort((a, b) => b - a);
  const contrasts = ctas.map(contrast).filter((c) => c !== null);

  let formFields = 0;
  document.querySelectorAll("form").forEach((f) => {
    const n = Array.from(f.querySelectorAll("input, select, textarea")).filter(
      (i) => visible(i) && ["hidden", "submit", "button", "reset"].indexOf((i.type || "").toLowerCase()) === -1
    ).length;
    formFields = Math.max(formFields, n);
  });

  const smallTargets = interactive.filter((el) => { const r = el.getBoundingClientRect(); return r.width < 44 || r.height < 44; });
  const imgs = Array.from(document.images);
  const nav = performance.getEntriesByType("navigation")[0];

  const metrics = {
    viewport_width: vw,
    viewport_height: vh,
    page_height: document.documentElement.scrollHeight,
    cta_count: ctas.length,
    above_fold_cta_count: foldCtas.length,
    cta_size_ratio: areas.length >= 2 ? Math.round((areas[0] / areas[1]) * 100) / 100 : 0,
    min_cta_contrast_ratio: contrasts.length ? Math.min.apply(null, contrasts) : 0,
    form_field_count: formFields,
    h1_count: document.querySelectorAll("h1").length,
    images_missing_alt: imgs.filter((i) => !i.hasAttribute("alt")).length,
    small_tap_targets: smallTargets.length,
    has_viewport_meta: document.querySelector('meta[name="viewport"]') ? 1 : 0,
    load_time_ms: nav ? Math.round(nav.loadEventEnd || nav.domContentLoadedEventEnd || 0) : 0,
  };

  // An inventory of the elements that matter for CRO, with exact selectors and boxes. The Auditor
  // cites these, which keeps its evidence checkable.
  const picked = new Set();
  const elements = [];
  function add(el, role) {
    if (picked.has(el) || elements.length >= maxElements || !visible(el)) return;
    picked.add(el);
    const s = getComputedStyle(el);
    elements.push({
      role: role,
      selector: selectorFor(el),
      tag: el.tagName.toLowerCase(),
      text: (el.innerText || el.value || el.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 100),
      bbox: box(el),
      above_fold: aboveFold(el),
      font_size: s.fontSize,
      color: s.color,
      background: s.backgroundColor,
      contrast: contrast(el),
    });
  }
  document.querySelectorAll("h1, h2").forEach((el) => add(el, "heading"));
  ctas.forEach((el) => add(el, "cta"));
  document.querySelectorAll("form").forEach((el) => add(el, "form"));
  Array.from(document.querySelectorAll("nav, header")).forEach((el) => add(el, "navigation"));
  imgs.filter(aboveFold).forEach((el) => add(el, "image"));
  interactive.forEach((el) => add(el, "link"));

  const text = (document.body ? document.body.innerText : "").replace(/\n{3,}/g, "\n\n").slice(0, 8000);
  return { metrics: metrics, elements: elements, text: text };
}
