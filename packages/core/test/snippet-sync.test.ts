import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { snippetRules } from "../src/experiments.ts";

test("the snippet enforces the same allowlists as the server", () => {
  const src = readFileSync(new URL("../../snippet/of.js", import.meta.url), "utf8");
  const match = src.match(/\/\*rules:start\*\/([\s\S]*?)\/\*rules:end\*\//);
  assert.ok(match, "rules markers missing from of.js");
  assert.deepEqual(JSON.parse(match[1]!), snippetRules(), "run: node scripts/sync-snippet-rules.ts");
});
