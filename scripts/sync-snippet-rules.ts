// Copies the op allowlists from packages/core into the snippet, so both enforce the same rules.
// Run after changing packages/core/src/experiments.ts:  node scripts/sync-snippet-rules.ts
import { readFileSync, writeFileSync } from "node:fs";
import { snippetRules } from "../packages/core/src/experiments.ts";

const file = new URL("../packages/snippet/of.js", import.meta.url);
const src = readFileSync(file, "utf8");
const next = src.replace(/\/\*rules:start\*\/[\s\S]*?\/\*rules:end\*\//, `/*rules:start*/${JSON.stringify(snippetRules())}/*rules:end*/`);
if (next === src && !src.includes(JSON.stringify(snippetRules()))) throw new Error("rules markers not found in of.js");
writeFileSync(file, next);
console.log("snippet rules updated");
