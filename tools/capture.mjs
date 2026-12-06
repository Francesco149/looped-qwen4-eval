#!/usr/bin/env node
// capture.mjs: look at a built web app the way a person would for the first minute, without a person.
//
//   node capture.mjs --url http://127.0.0.1:8123/ws/ --steps tasks/build/<task>/capture.json --out DIR
//                    [--width 1600 --height 900] [--chromium /usr/bin/chromium]
//
// Starts a headless Chromium (software WebGL, so it runs anywhere and every run renders alike), drives the
// page over the DevTools protocol with trusted input (real mouse and key events, not synthetic DOM events)
// and writes screenshots plus page.json: console errors, uncaught exceptions, failed requests, what
// controls the page has, its visible text. The pictures go to the blind judge and the gallery (README.md);
// page.json is the automatic part of the read.
//
// Steps file: a JSON list of [op, ...args]:
//   ["wait", ms]                         ["shot", "name"]                  ["goto", "?demo=1" | "/path" | url]
//   ["move", x, y]                       ["click", x, y]                   ["dblclick", x, y]
//   ["drag", [[x, y], ...], msPerLeg]    ["wheel", x, y, deltaY]           ["key", "Space" | "a" | "Enter" ...]
//   ["keydown", key] ["keyup", key]      ["clickText", "regex"]            ["strip", "name", n, intervalMs]
//   ["circle", x, y, r, ms]  (a slow mouse circle: tilt effects)           ["eval", "js expression"]
// x, y are fractions of the viewport (0..1). "clickText" clicks the first visible button-like element whose
// text, title or aria-label matches (no match is recorded, not an error). Needs node >= 22 (global WebSocket).
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, a, i, all) => {
  if (a.startsWith("--")) acc.push([a.slice(2), all[i + 1] && !all[i + 1].startsWith("--") ? all[i + 1] : "1"]);
  return acc;
}, []));
const URL0 = args.url ?? (console.error("--url required"), process.exit(2));
const OUT = args.out ?? (console.error("--out required"), process.exit(2));
const W = +(args.width ?? 1600), H = +(args.height ?? 900);
const steps = args.steps ? JSON.parse(readFileSync(args.steps, "utf8")) : [["wait", 8000], ["shot", "load"]];
mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const profile = mkdtempSync(join(tmpdir(), "dsh-bench-chromium-"));
const chrome = spawn(args.chromium ?? "chromium", [
  "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
  "--no-default-browser-check", "--disable-extensions", "--mute-audio", "--hide-scrollbars",
  "--autoplay-policy=no-user-gesture-required", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
  "--ignore-gpu-blocklist", "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
  `--window-size=${W},${H}`, "about:blank",
], { stdio: ["ignore", "ignore", "pipe"] });
let stderr = "";
const wsBrowser = await new Promise((resolve, reject) => {
  const t = setTimeout(() => reject(new Error("chromium did not start: " + stderr.slice(-400))), 30000);
  chrome.stderr.on("data", (d) => {
    stderr += d;
    const m = stderr.match(/DevTools listening on (ws:\/\/\S+)/);
    if (m) { clearTimeout(t); resolve(m[1]); }
  });
  chrome.on("exit", (c) => reject(new Error("chromium exited " + c + ": " + stderr.slice(-400))));
});
const port = new URL(wsBrowser).port;
const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = targets.find((t) => t.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });

let seq = 0;
const pending = new Map();
const report = { url: URL0, viewport: [W, H], console_errors: [], console_warnings: 0, exceptions: [],
  failed_requests: [], steps: [], shots: [] };
ws.onmessage = (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const { resolve, reject } = pending.get(m.id);
    pending.delete(m.id);
    m.error ? reject(new Error(m.error.message)) : resolve(m.result);
    return;
  }
  if (m.method === "Runtime.consoleAPICalled") {
    const text = m.params.args.map((a) => a.value ?? a.description ?? "").join(" ").slice(0, 400);
    if (m.params.type === "error") report.console_errors.push(text);
    else if (m.params.type === "warning") report.console_warnings++;
  } else if (m.method === "Runtime.exceptionThrown") {
    const d = m.params.exceptionDetails;
    report.exceptions.push(((d.exception && d.exception.description) || d.text || "").slice(0, 400));
  } else if (m.method === "Log.entryAdded" && m.params.entry.level === "error") {
    report.console_errors.push((m.params.entry.text + " " + (m.params.entry.url ?? "")).slice(0, 400));
  } else if (m.method === "Network.loadingFailed" && !m.params.canceled) {
    report.failed_requests.push(m.params.errorText);
  } else if (m.method === "Network.responseReceived" && m.params.response.status >= 400) {
    report.failed_requests.push(m.params.response.status + " " + m.params.response.url.slice(0, 200));
  }
};
const cdp = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++seq;
  pending.set(id, { resolve, reject });
  ws.send(JSON.stringify({ id, method, params }));
  setTimeout(() => pending.has(id) && (pending.delete(id), reject(new Error("cdp timeout " + method))), Number(process.env.CAPTURE_CDP_TIMEOUT_MS ?? 60000)); // env: a heavy software-GL page
});
const evaluate = async (expression) => {
  const r = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  return r.result ? r.result.value : undefined;
};

await cdp("Page.enable"); await cdp("Runtime.enable"); await cdp("Log.enable"); await cdp("Network.enable");
await cdp("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false });

const px = (x, y) => [Math.round(x * W), Math.round(y * H)];
// Modifier keys that are down: DevTools wants them as a bitmask on every later key and mouse event (a "z"
// sent between a Control keydown and keyup is otherwise a bare "z").
const MOD = { Alt: 1, Control: 2, Meta: 4, Shift: 8 };
let mods = 0;
const mouse = (type, x, y, extra = {}) =>
  cdp("Input.dispatchMouseEvent", { type, x, y, button: "none", modifiers: mods, ...extra });
const KEYS = { Space: [" ", "Space", 32], Enter: ["Enter", "Enter", 13], Escape: ["Escape", "Escape", 27],
  ArrowLeft: ["ArrowLeft", "ArrowLeft", 37], ArrowUp: ["ArrowUp", "ArrowUp", 38],
  ArrowRight: ["ArrowRight", "ArrowRight", 39], ArrowDown: ["ArrowDown", "ArrowDown", 40],
  Tab: ["Tab", "Tab", 9], Shift: ["Shift", "ShiftLeft", 16], Control: ["Control", "ControlLeft", 17],
  Alt: ["Alt", "AltLeft", 18], Meta: ["Meta", "MetaLeft", 91], Delete: ["Delete", "Delete", 46] };
const keyEvent = (type, k) => {
  const [key, code, vk] = KEYS[k] ?? [k, k.length === 1 ? "Key" + k.toUpperCase() : k, k.toUpperCase().charCodeAt(0)];
  if (MOD[key]) mods = type === "keyDown" ? mods | MOD[key] : mods & ~MOD[key];
  // a chord (Control+z) types nothing: no text, so the page gets keydown without a keypress
  const text = type === "keyDown" && key.length === 1 && !(mods & ~MOD.Shift) ? key : undefined;
  return cdp("Input.dispatchKeyEvent",
    { type: type === "keyDown" && !text ? "rawKeyDown" : type, key, code, modifiers: mods,
      windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, text });
};
let shotNo = 0;
const shot = async (name) => {
  const r = await cdp("Page.captureScreenshot", { format: "png" });
  const file = `${String(++shotNo).padStart(2, "0")}-${name}.png`;
  writeFileSync(join(OUT, file), Buffer.from(r.data, "base64"));
  report.shots.push(file);
};
const goto = async (target) => {
  const url = /^https?:/.test(target) ? target
    : target.startsWith("?") ? URL0.replace(/[?#].*$/, "") + target : new URL(target, URL0).href;
  const loaded = new Promise((r) => {
    const prev = ws.onmessage;
    const t = setTimeout(r, 30000);
    ws.onmessage = (ev) => { prev(ev); if (JSON.parse(ev.data).method === "Page.loadEventFired") { clearTimeout(t); ws.onmessage = prev; r(); } };
  });
  await cdp("Page.navigate", { url });
  await loaded;
};

const CLICK_TEXT = (re) => `(() => {
  const re = new RegExp(${JSON.stringify(re)}, "i");
  const els = [...document.querySelectorAll("button, [role=button], a, input[type=button], input[type=submit], label, summary, [onclick]")];
  for (const el of els) {
    const r = el.getBoundingClientRect();
    const label = [el.innerText, el.value, el.title, el.getAttribute("aria-label")].filter(Boolean).join(" ");
    if (r.width > 4 && r.height > 4 && r.bottom > 0 && r.right > 0 && re.test(label))
      return [r.left + r.width / 2, r.top + r.height / 2, label.slice(0, 60)];
  }
  return null;
})()`;

const run = async (step) => {
  const [op, ...a] = step;
  const entry = { op, args: a };
  switch (op) {
    case "wait": await sleep(a[0]); break;
    case "shot": await shot(a[0]); break;
    case "goto": await goto(a[0]); break;
    case "move": await mouse("mouseMoved", ...px(a[0], a[1])); break;
    case "click": case "dblclick": {
      const [x, y] = px(a[0], a[1]);
      await mouse("mouseMoved", x, y);
      for (let n = 1; n <= (op === "dblclick" ? 2 : 1); n++) {
        await mouse("mousePressed", x, y, { button: "left", clickCount: n });
        await mouse("mouseReleased", x, y, { button: "left", clickCount: n });
      }
      break;
    }
    case "drag": {
      const pts = a[0].map(([x, y]) => px(x, y));
      await mouse("mouseMoved", ...pts[0]);
      await mouse("mousePressed", ...pts[0], { button: "left", clickCount: 1 });
      for (let i = 1; i < pts.length; i++) {
        for (let s = 1; s <= 12; s++) {
          await mouse("mouseMoved", Math.round(pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * s / 12),
            Math.round(pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * s / 12), { button: "left", buttons: 1 });
          await sleep((a[1] ?? 240) / 12);
        }
      }
      await mouse("mouseReleased", ...pts.at(-1), { button: "left", clickCount: 1 });
      break;
    }
    case "circle": {
      const [cx, cy, r, ms] = a;
      for (let i = 0; i <= 48; i++) {
        const t = i / 48 * Math.PI * 2;
        await mouse("mouseMoved", ...px(cx + Math.cos(t) * r, cy + Math.sin(t) * r * W / H));
        await sleep((ms ?? 2400) / 48);
      }
      break;
    }
    case "wheel": {
      const [x, y] = px(a[0], a[1]);
      await mouse("mouseWheel", x, y, { deltaX: 0, deltaY: a[2] });
      break;
    }
    case "key": await keyEvent("keyDown", a[0]); await sleep(60); await keyEvent("keyUp", a[0]); break;
    case "keydown": await keyEvent("keyDown", a[0]); break;
    case "keyup": await keyEvent("keyUp", a[0]); break;
    case "clickText": {
      const hit = await evaluate(CLICK_TEXT(a[0]));
      entry.matched = hit ? hit[2] : null;
      if (hit) {
        const [x, y] = [Math.round(hit[0]), Math.round(hit[1])];
        await mouse("mouseMoved", x, y);
        await mouse("mousePressed", x, y, { button: "left", clickCount: 1 });
        await mouse("mouseReleased", x, y, { button: "left", clickCount: 1 });
      }
      break;
    }
    case "strip": for (let i = 0; i < a[1]; i++) { await shot(`${a[0]}-${String(i + 1).padStart(2, "0")}`); await sleep(a[2]); } break;
    case "eval": entry.value = await evaluate(a[0]); break;
    default: entry.error = "unknown op";
  }
  report.steps.push(entry);
};

let failure = null;
try {
  await goto(URL0);
  for (const step of steps) await run(step);
  report.page = await evaluate(`(() => {
    const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
    const count = (sel) => [...document.querySelectorAll(sel)].filter(vis).length;
    return { title: document.title, canvases: count("canvas"), buttons: count("button, [role=button], input[type=button]"),
      inputs: count("input, select, textarea"), ranges: count("input[type=range]"),
      text: (document.body ? document.body.innerText : "").replace(/\\s+/g, " ").slice(0, 3000),
      webgl: (() => { try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); } catch { return false; } })() };
  })()`);
} catch (e) {
  failure = String(e && e.message || e);
}
report.error = failure;
report.console_errors = [...new Set(report.console_errors)].slice(0, 40);
report.exceptions = [...new Set(report.exceptions)].slice(0, 40);
report.failed_requests = [...new Set(report.failed_requests)].slice(0, 40);
writeFileSync(join(OUT, "page.json"), JSON.stringify(report, null, 1));
try { ws.close(); } catch {}
chrome.kill("SIGTERM");
await sleep(500);
try { rmSync(profile, { recursive: true, force: true }); } catch {}
console.log(JSON.stringify({ out: OUT, shots: report.shots.length, console_errors: report.console_errors.length,
  exceptions: report.exceptions.length, failed_requests: report.failed_requests.length, error: failure }));
process.exit(failure ? 1 : 0);
