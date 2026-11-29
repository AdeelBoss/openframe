// Runs inside a page for the QA Guard. Measures the elements a variant touches.
// Called on the original page and again on the changed page; the QA Guard reports only what is new.
// width is the device width: with mobile emulation, innerWidth grows to fit overflowing content,
// the way a phone zooms out, so it can't be used to detect overflow.
({ selectors, width }) => {
  const vw = width;
  function visible(el) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0.05;
  }
  function label(el) {
    const id = el.id ? "#" + el.id : "";
    const text = (el.innerText || el.value || "").trim().replace(/\s+/g, " ").slice(0, 40);
    return el.tagName.toLowerCase() + id + (text ? ' "' + text + '"' : "");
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
    const a = luminance(fg) + 0.05, b = luminance(backgroundOf(el)) + 0.05;
    return Math.round((Math.max(a, b) / Math.min(a, b)) * 100) / 100;
  }
  function largeText(el) {
    const s = getComputedStyle(el);
    const size = parseFloat(s.fontSize);
    return size >= 24 || (size >= 18.66 && Number(s.fontWeight) >= 700);
  }

  const changed = new Set();
  selectors.forEach((sel) => { try { document.querySelectorAll(sel).forEach((e) => changed.add(e)); } catch (e) { /* invalid */ } });
  document.querySelectorAll("[data-of-op]").forEach((e) => changed.add(e));
  const targets = Array.from(changed).filter(visible);
  const interactive = Array.from(document.querySelectorAll("a[href], button, input, select, textarea, [role=button]")).filter(visible);

  const overlaps = [];
  targets.forEach((t) => {
    const a = t.getBoundingClientRect();
    interactive.forEach((o) => {
      if (o === t || o.contains(t) || t.contains(o)) return;
      const b = o.getBoundingClientRect();
      const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (w <= 0 || h <= 0) return;
      const smaller = Math.min(a.width * a.height, b.width * b.height);
      if (w * h > 4 && w * h > 0.1 * smaller) overlaps.push(label(t) + " overlaps " + label(o));
    });
  });
  const offscreen = targets
    .filter((t) => { const r = t.getBoundingClientRect(); return r.right > vw + 1 || r.left < -1; })
    .map((t) => label(t) + " extends past the screen edge");
  const lowContrast = [];
  targets.forEach((t) => {
    if (!(t.innerText || "").trim()) return;
    const c = contrast(t);
    const need = largeText(t) ? 3 : 4.5;
    if (c !== null && c < need) lowContrast.push(label(t) + " has contrast " + c + ":1 (needs " + need + ":1)");
  });
  const pageWidth = document.documentElement.scrollWidth;
  return {
    viewport_width: vw,
    page_width: pageWidth,
    overflow: pageWidth > vw + 1,
    overlaps: overlaps.slice(0, 20),
    offscreen: offscreen.slice(0, 20),
    low_contrast: lowContrast.slice(0, 20),
    changed_count: targets.length,
  };
}
