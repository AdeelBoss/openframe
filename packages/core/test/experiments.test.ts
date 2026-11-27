import { test } from "node:test";
import assert from "node:assert/strict";
import { DomOp, Experiment } from "../src/experiments.ts";

test("accepts the V1 operations", () => {
  for (const op of [
    { op: "setText", selector: "h1", text: "Hello" },
    { op: "setAttr", selector: "a", name: "href", value: "/pricing" },
    { op: "setAttr", selector: "a", name: "href", value: "https://example.com/plans?x=1#top" },
    { op: "setAttr", selector: "img", name: "alt", value: "Coffee beans" },
    { op: "setStyle", selector: ".btn", styles: { "background-color": "#000", "box-shadow": "0 2px 0 rgba(0, 0, 0, 0.3)" } },
    { op: "hide", selector: ".popup" },
    { op: "createElement", selector: ".hero", position: "beforeend", tag: "p", text: "4.9 from 2,000 reviews" },
    { op: "createElement", selector: ".hero", position: "beforeend", tag: "a", text: "See plans", attrs: { href: "/plans", class: "btn" } },
  ]) {
    assert.equal(DomOp.safeParse(op).success, true, JSON.stringify(op));
  }
});

test("blocks anything that could run code, load content or fake the page", () => {
  for (const op of [
    // V1 has no HTML insertion and no move
    { op: "insertHTML", selector: "body", position: "beforeend", html: "<p>hi</p>" },
    { op: "move", selector: ".a", target: ".b", position: "beforeend" },
    // attributes outside the allowlist, or unsafe values
    { op: "setAttr", selector: "a", name: "onclick", value: "steal()" },
    { op: "setAttr", selector: "a", name: "style", value: "color:red" },
    { op: "setAttr", selector: "img", name: "src", value: "https://tracker.example/pixel.gif" },
    { op: "setAttr", selector: "a", name: "href", value: "javascript:steal()" },
    { op: "setAttr", selector: "a", name: "href", value: " javascript:steal()" },
    { op: "setAttr", selector: "a", name: "href", value: "jav&#x61;script:steal()" },
    { op: "setAttr", selector: "a", name: "href", value: "//evil.example" },
    { op: "setAttr", selector: "a", name: "href", value: "http://insecure.example" },
    { op: "setAttr", selector: "a", name: "href", value: "data:text/html,hi" },
    { op: "setAttr", selector: "a", name: "class", value: "x\" onmouseover=\"y" },
    // styles outside the allowlist, or unsafe values
    { op: "setStyle", selector: "a", styles: { position: "fixed" } },
    { op: "setStyle", selector: "a", styles: { "z-index": "9999" } },
    { op: "setStyle", selector: "a", styles: { "background-image": "url(https://tracker.example/t)" } },
    { op: "setStyle", selector: "a", styles: { color: "red !important" } },
    { op: "setStyle", selector: "a", styles: { color: "var(--x)" } },
    { op: "setStyle", selector: "a", styles: { color: "expression(alert(1))" } },
    // elements outside the allowlist
    { op: "createElement", selector: "body", position: "beforeend", tag: "script", text: "steal()" },
    { op: "createElement", selector: "body", position: "beforeend", tag: "iframe", text: "" },
    { op: "createElement", selector: "body", position: "beforeend", tag: "form", text: "" },
    { op: "createElement", selector: "body", position: "beforeend", tag: "img", text: "", attrs: { alt: "x" } },
    { op: "createElement", selector: "body", position: "beforeend", tag: "a", text: "x", attrs: { onclick: "steal()" } },
    { op: "createElement", selector: "body", position: "beforeend", tag: "a", text: "x", attrs: { href: "javascript:x" } },
    { op: "eval", selector: "a", code: "steal()" },
  ]) {
    assert.equal(DomOp.safeParse(op).success, false, JSON.stringify(op));
  }
});

const valid = {
  id: "exp_1",
  name: "Test",
  mode: "real",
  status: "live",
  pages: ["/"],
  variants: [
    { id: "control", weight: 50, ops: [] },
    { id: "b", weight: 50, ops: [{ op: "setText", selector: "h1", text: "Hi" }] },
  ],
  goals: [{ id: "buy", type: "click", selector: "#buy" }],
  primary_goal: "buy",
};

test("accepts a well-formed experiment", () => {
  assert.equal(Experiment.safeParse(valid).success, true);
});

test("requires a mode, a control first, unique IDs and a real primary goal", () => {
  const { mode: _mode, ...noMode } = valid;
  assert.equal(Experiment.safeParse(noMode).success, false);
  assert.equal(Experiment.safeParse({ ...valid, mode: "demo" }).success, false);
  assert.equal(Experiment.safeParse({ ...valid, variants: [valid.variants[1], valid.variants[0]] }).success, false);
  assert.equal(Experiment.safeParse({ ...valid, variants: [valid.variants[0], { ...valid.variants[1], id: "control" }] }).success, false);
  assert.equal(Experiment.safeParse({ ...valid, primary_goal: "nope" }).success, false);
});
