// Runs inside the page for a simulated visitor. Lists what the visitor can interact with, numbered,
// most relevant first (what is on screen, then the rest). Links that would open new tabs are kept in
// the same tab, so the visit stays one page at a time.
(maxElements) => {
  document.querySelectorAll("a[target]").forEach((a) => a.removeAttribute("target"));
  const vh = window.innerHeight;
  function visible(el) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0.05;
  }
  function cssEscape(v) { return window.CSS && CSS.escape ? CSS.escape(v) : v.replace(/[^a-zA-Z0-9_-]/g, "\\$&"); }
  function selectorFor(el) {
    if (el.id && document.querySelectorAll("#" + cssEscape(el.id)).length === 1) return "#" + cssEscape(el.id);
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement) {
      if (node.id && document.querySelectorAll("#" + cssEscape(node.id)).length === 1) { parts.unshift("#" + cssEscape(node.id)); break; }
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
  function label(el) {
    const text = (el.innerText || el.value || "").trim().replace(/\s+/g, " ");
    return (text || el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("name") || el.getAttribute("title") || "").slice(0, 80);
  }
  const all = Array.from(
    document.querySelectorAll("a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=link], [role=tab]")
  ).filter(visible);
  const onScreen = (el) => { const r = el.getBoundingClientRect(); return r.bottom > 0 && r.top < vh; };
  all.sort((a, b) => (onScreen(b) ? 1 : 0) - (onScreen(a) ? 1 : 0));
  const elements = all.slice(0, maxElements).map((el, i) => {
    const r = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    return {
      ref: i + 1,
      tag: tag,
      kind: tag === "a" || el.getAttribute("role") === "link" ? "link" : ["input", "select", "textarea"].indexOf(tag) !== -1 ? "field" : "button",
      type: (el.getAttribute("type") || "").toLowerCase(),
      text: label(el),
      href: tag === "a" ? el.getAttribute("href") : null,
      selector: selectorFor(el),
      on_screen: onScreen(el),
      bbox: [Math.round(r.left), Math.round(r.top + scrollY), Math.round(r.width), Math.round(r.height)],
    };
  });
  return {
    url: location.href,
    title: document.title,
    scroll_y: Math.round(scrollY),
    page_height: document.documentElement.scrollHeight,
    viewport_height: vh,
    text: (document.body ? document.body.innerText : "").replace(/\n{3,}/g, "\n\n").slice(0, 2500),
    elements: elements,
  };
}
