// Grader-side runner. One process runs a batch of checks against an engine, a fresh sheet per check.
//
//   bun run runner.js <engine.js as a file: URL> <ops.json> <out.jsonl>
//
// ops.json is [{ i, ops: [...] }]: operations only. This process never sees a check's name or what
// it expects; it reports what the engine returned and hidden/grade.py does the comparing.
//
// Progress goes to <out.jsonl>, one line at a time, so the watchdog in grade.py knows which check
// is running:  "B <i>" before a check,  "R {i, obs, threw}" after it,  "F <why>" if the engine
// cannot be loaded. Nothing the engine prints is read.

import { appendFileSync, readFileSync } from "node:fs";

const [engineUrl, opsPath, outPath] = process.argv.slice(2);
const emit = (line) => appendFileSync(outPath, line + "\n");

const encode = (value) => {
  if (value === null || value === undefined) return ["null"];
  if (typeof value === "number") return Number.isFinite(value) ? ["num", value] : ["nan", String(value)];
  if (typeof value === "string") return ["str", value];
  if (typeof value === "boolean") return ["bool", value];
  return ["other", typeof value];
};

let engine;
try {
  engine = await import(engineUrl);
} catch (error) {
  emit("F " + JSON.stringify(String(error).slice(0, 300)));
  process.exit(0);
}
if (typeof engine.createSheet !== "function") {
  emit("F " + JSON.stringify("src/engine.js does not export createSheet"));
  process.exit(0);
}

const batch = JSON.parse(readFileSync(opsPath, "utf8"));

for (const check of batch) {
  emit("B " + check.i);
  const obs = [];
  let threw = null;
  let at = 0;
  try {
    const sheets = { s: engine.createSheet() };
    let sheet = sheets.s;
    for (; at < check.ops.length; at++) {
      const [verb, a, b] = check.ops[at];
      if (verb === "set") sheet.set(a, b);
      else if (verb === "get") obs.push(encode(sheet.get(a)));
      else if (verb === "input") obs.push(encode(sheet.getInput(a)));
      else if (verb === "call") sheet[a](...b);
      else if (verb === "ret") obs.push(encode(sheet[a](...b)));
      else if (verb === "csv") obs.push(encode(sheet.toCSV()));
      else if (verb === "savetype") obs.push(encode(typeof sheet.save()));
      else if (verb === "undoall") {
        let left = a;
        while (left-- > 0 && sheet.undo() === true);
      } else if (verb === "new") sheet = sheets[a] = engine.createSheet();
      else if (verb === "use") sheet = sheets[a];
      else if (verb === "reload") sheet = sheets[a] = engine.loadSheet(sheet.save());
      else if (verb === "csvto") {
        const text = sheet.toCSV();
        sheet = sheets[a] = engine.createSheet();
        sheet.importCSV(text);
      } else throw new Error("runner: unknown operation " + verb);
    }
  } catch (error) {
    threw = { op: at, msg: String((error && error.message) || error).slice(0, 200) };
  }
  let line;
  try {
    line = JSON.stringify({ i: check.i, obs, threw });
  } catch {
    line = JSON.stringify({ i: check.i, obs: [], threw: { op: at, msg: "unprintable result" } });
  }
  emit("R " + line);
  // Each check starts from a collected heap, so one check's garbage is not counted against the next.
  if (typeof Bun !== "undefined") Bun.gc(true);
}
process.exit(0);
