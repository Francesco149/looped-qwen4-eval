// How my scripts use the engine. Run: bun scripts/smoke.js
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createSheet } from "../src/engine.js";

const sheet = createSheet();
sheet.set("A1", "19.5");
sheet.set("A2", "4");
sheet.set("A3", "=A1*A2");
assert.equal(sheet.get("A3"), 78);
assert.equal(sheet.getInput("A3"), "=A1*A2");

const budget = createSheet();
budget.importCSV(readFileSync(new URL("../samples/budget.csv", import.meta.url), "utf8"));
assert.equal(budget.get("E7"), 13732);

console.log("ok");
