import { test } from "node:test";
import assert from "node:assert/strict";
import { validateFinding, confidenceProfile, type PageSnapshot, type Finding } from "../src/evidence.ts";

const snapshot: PageSnapshot = {
  url: "https://shop.example.com/",
  html: `<html><body>
    <section class="hero">
      <a class="btn" id="a">Shop</a><a class="btn" id="b">Subscribe</a><a class="btn" id="c">Cafés</a>
    </section></body></html>`,
  screenshots: [
    { id: "shot_desktop_01", viewport: "desktop", width: 1440, height: 900 },
    { id: "shot_mobile_01", viewport: "mobile", width: 390, height: 844 },
  ],
  metrics: { cta_size_ratio: 1.08, min_contrast_ratio: 4.8 },
};

function finding(overrides: Partial<Finding> = {}): Finding {
  return {
    id: "f_012",
    category: "conversion",
    priority: "high",
    page_url: "https://shop.example.com/",
    observation: "Hero contains 3 CTAs with similar visual weight",
    evidence: [
      { type: "dom", selector: "section.hero a.btn", expected_count: 3 },
      { type: "screenshot", screenshot_id: "shot_desktop_01", bbox: [120, 340, 860, 80] },
      { type: "metric", name: "cta_size_ratio", value: 1.08 },
    ],
    inference: "Visitors face competing choices before the value is clear",
    heuristic: "single_primary_action",
    proposed_change: "Keep one primary CTA and style the others as links",
    predicted_effect: { metric: "primary_cta_ctr", direction: "up" },
    ...overrides,
  };
}

test("verifies a finding whose evidence matches the snapshot", () => {
  const result = validateFinding(finding(), snapshot);
  assert.equal(result.status, "verified");
  assert.deepEqual(result.status === "verified" && result.confidence, {
    observation: "verified",
    interpretation: "medium", // single_primary_action is a medium-strength heuristic
    hypothesis: { status: "untested" },
  });
});

test("rejects a DOM count that does not match", () => {
  const result = validateFinding(
    finding({ evidence: [{ type: "dom", selector: "section.hero a.btn", expected_count: 2 }] }),
    snapshot,
  );
  assert.equal(result.status, "rejected");
  assert.match(result.status === "rejected" ? result.reasons.join() : "", /matches 3 element\(s\), finding claims 2/);
});

test("rejects a selector that matches nothing (hallucinated element)", () => {
  const result = validateFinding(
    finding({ evidence: [{ type: "dom", selector: "#hero-video", expected_count: 1 }] }),
    snapshot,
  );
  assert.equal(result.status, "rejected");
});

test("rejects an invalid CSS selector without throwing", () => {
  const result = validateFinding(finding({ evidence: [{ type: "dom", selector: "a[[", expected_count: 1 }] }), snapshot);
  assert.equal(result.status, "rejected");
  assert.match(result.status === "rejected" ? result.reasons.join() : "", /invalid CSS selector/);
});

test("rejects a missing screenshot and an out-of-bounds box", () => {
  const missing = validateFinding(
    finding({ evidence: [{ type: "screenshot", screenshot_id: "nope", bbox: [0, 0, 10, 10] }] }),
    snapshot,
  );
  assert.equal(missing.status, "rejected");
  const outside = validateFinding(
    finding({ evidence: [{ type: "screenshot", screenshot_id: "shot_mobile_01", bbox: [300, 0, 200, 50] }] }),
    snapshot,
  );
  assert.equal(outside.status, "rejected");
});

test("checks metrics against what the Scout measured", () => {
  const close = validateFinding(finding({ evidence: [{ type: "metric", name: "cta_size_ratio", value: 1.1 }] }), snapshot);
  assert.equal(close.status, "verified");
  const wrong = validateFinding(finding({ evidence: [{ type: "metric", name: "cta_size_ratio", value: 2.5 }] }), snapshot);
  assert.equal(wrong.status, "rejected");
  const unmeasured = validateFinding(finding({ evidence: [{ type: "metric", name: "bounce_rate", value: 0.6 }] }), snapshot);
  assert.equal(unmeasured.status, "rejected");
});

test("rejects interpretation in the observation field", () => {
  const result = validateFinding(finding({ observation: "Three CTAs may confuse visitors in the hero" }), snapshot);
  assert.equal(result.status, "rejected");
  assert.match(result.status === "rejected" ? result.reasons.join() : "", /move it to inference/);
});

test("rejects a finding about a different page", () => {
  const result = validateFinding(finding({ page_url: "https://shop.example.com/pricing" }), snapshot);
  assert.equal(result.status, "rejected");
});

test("rejects malformed input and extra fields", () => {
  assert.equal(validateFinding({ id: "x" }, snapshot).status, "rejected");
  assert.equal(validateFinding({ ...finding(), confidence: 0.87 }, snapshot).status, "rejected");
});

test("confidence is separate per layer and never comes from the model", () => {
  // Verified facts do not make the interpretation strong: that depends on the heuristic table.
  assert.equal(confidenceProfile(finding({ heuristic: "form_field_reduction" })).interpretation, "high");
  assert.equal(confidenceProfile(finding()).interpretation, "medium");
  assert.equal(confidenceProfile(finding({ heuristic: "made_up_rule" })).interpretation, "low");
  // One kind of evidence weakens the interpretation by a level.
  const oneType = finding({ heuristic: "form_field_reduction", evidence: [{ type: "dom", selector: "a", expected_count: 3 }] });
  assert.equal(confidenceProfile(oneType).interpretation, "medium");
  // The hypothesis stays untested until there is data from real experiments.
  assert.deepEqual(confidenceProfile(finding()).hypothesis, { status: "untested" });
  assert.deepEqual(confidenceProfile(finding(), { similar_tests: 5, wins: 3 }).hypothesis, { status: "prior", similar_tests: 5, wins: 3 });
});

test("passes a Librarian prior through to the verified result", () => {
  const result = validateFinding(finding(), snapshot, { prior: { similar_tests: 4, wins: 1 } });
  assert.equal(result.status, "verified");
  assert.deepEqual(result.status === "verified" && result.confidence.hypothesis, { status: "prior", similar_tests: 4, wins: 1 });
});
