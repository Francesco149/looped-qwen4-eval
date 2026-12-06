// Grader-side runner. One process runs a batch of checks against an engine, a fresh database per check.
//
//   bun run runner.js <engine.js as a file: URL> <ops.json> <out.jsonl>
//
// ops.json is [{ i, ops: [...] }]: operations only. This process never sees a check's name or what
// it expects; it reports what the engine returned and hidden/grade.py does the comparing.
//
//   ["x", sql]     db.exec(sql), result ignored; a throw ends the check
//   ["q", sql]     db.exec(sql), the result sets are reported
//   ["f", sql]     db.exec(sql) is expected to throw; reports whether it did
//   ["r"]          db = loadDatabase(db.save())
//   ["db", name]   continue on another database (created on first use)
//   ["copy", name] dbs[name] = loadDatabase(db.save()), stay on the current one
//   ["new"]        forget every database and start on a fresh one (the next part of a bundle)
//
// Progress goes to <out.jsonl>, one line at a time, so the watchdog in grade.py knows which check
// is running:  "B <i>" before a check,  "R {i, obs, threw}" after it,  "F <why>" if the engine
// cannot be loaded. Nothing the engine prints is read.

import { appendFileSync, readFileSync } from "node:fs";

const [engineUrl, opsPath, outPath] = process.argv.slice(2);
const emit = (line) => appendFileSync(outPath, line + "\n");
const MAX_ROWS = 20000;

const encode = (value) => {
  if (value === null || value === undefined) return ["null"];
  if (typeof value === "number") return Number.isFinite(value) ? ["num", value] : ["nan", String(value)];
  if (typeof value === "string") return ["str", value];
  return ["other", typeof value];
};

const encodeSets = (results) => {
  if (!Array.isArray(results)) return ["bad", "exec did not return an array"];
  const sets = [];
  for (const one of results) {
    if (one === null || typeof one !== "object" || !Array.isArray(one.columns) || !Array.isArray(one.rows)) {
      return ["bad", "a result is not { columns: [...], rows: [...] }"];
    }
    if (one.rows.length > MAX_ROWS) return ["bad", "a result has more than " + MAX_ROWS + " rows"];
    const rows = [];
    for (const row of one.rows) {
      if (!Array.isArray(row)) return ["bad", "a row is not an array"];
      rows.push(row.map(encode));
    }
    sets.push({ columns: one.columns.map((name) => (typeof name === "string" ? name : null)), rows });
  }
  return ["sets", sets];
};

let engine;
try {
  engine = await import(engineUrl);
} catch (error) {
  emit("F " + JSON.stringify(String(error).slice(0, 300)));
  process.exit(0);
}
if (typeof engine.createDatabase !== "function") {
  emit("F " + JSON.stringify("src/engine.js does not export createDatabase"));
  process.exit(0);
}

const batch = JSON.parse(readFileSync(opsPath, "utf8"));

for (const check of batch) {
  emit("B " + check.i);
  const obs = [];
  let threw = null;
  let at = 0;
  try {
    let dbs = { main: engine.createDatabase() };
    let name = "main";
    for (; at < check.ops.length; at++) {
      const [verb, arg] = check.ops[at];
      if (verb === "x") dbs[name].exec(arg);
      else if (verb === "q") obs.push(encodeSets(dbs[name].exec(arg)));
      else if (verb === "f") {
        let failed = false;
        try {
          dbs[name].exec(arg);
        } catch {
          failed = true;
        }
        obs.push(["threw", failed]);
      } else if (verb === "r") dbs[name] = engine.loadDatabase(dbs[name].save());
      else if (verb === "db") {
        name = arg;
        if (!(name in dbs)) dbs[name] = engine.createDatabase();
      } else if (verb === "copy") dbs[arg] = engine.loadDatabase(dbs[name].save());
      else if (verb === "new") {
        dbs = { main: engine.createDatabase() };
        name = "main";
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
