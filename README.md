# looped-qwen4-eval

A standalone, turnkey evaluation subset for testing **Looped Qwen4-35B-A3B** ([`sliderforthewin/Looped-Qwen4-35B-A3B`](https://huggingface.co/sliderforthewin/Looped-Qwen4-35B-A3B)) across looping depths (`T=2`, `T=3`, `T=3 + LoopCD`, `T=4`) against **true pre-patch stock Qwen4-35B-A3B** (`UD-Q4_K_XL` + MTP).

Companion engine fork (optimized for **16 GiB RDNA3 RX 7800 XT + 128 GiB host RAM MoE streaming**): **[`Francesco149/Avalon-looped-qwen4`](https://github.com/Francesco149/Avalon-looped-qwen4)**.

---

> ## ⚠️ HUGE CAVEAT — Sample Size & Variance
>
> **Every agentic result in this repo is `n = 1` per configuration.** Given how stochastic LLMs and multi-step coding agents are, **a single trial per arm is nowhere near enough to claim statistical confidence** that any individual score delta (for example, `0.73` vs `0.78` vs `0.89` vs `0.71` on `sheet-engine`) is not run-to-run variance.
>
> Treat the numerical scores below as **directional early signal**, not a statistically powered benchmark. What *is* higher-signal are **repeatable qualitative failure modes** that showed up across multiple independent runs — most notably, **3 out of 3 looped configurations (`T=2`, `T=3`, `T=3 + LoopCD`) independently fell into the exact same greenfield over-research trap on `sql-playground`**, downloading SQLite's C source tree and spending all 90 minutes inspecting C internals instead of writing `src/engine.js`.
>
> **Constrained tool calling (`LLAMA_NO_TOOL_GRAMMAR=1`) also needs a closer look:** our single unconstrained A/B run (`T=2` on `sheet-engine`) died mid-session with a streaming tool-call diff error (`Invalid diff: now finding less tool calls!`). That single fatal is enough for us to avoid disabling grammar constraints on this fork for now, **but it is not a final verdict on unconstrained tool calling in general** — the failure could be tied to output-token budget / truncation or Avalon's streaming parser diff logic, and should be cross-checked in a follow-up session against engines that natively implement an unconstrained tool toggle (such as PolyStrata).

---

## Summary of Our Results (`n = 1`, RX 7800 XT 16 GiB + 128 GiB RAM)

- **Baseline note**: All comparisons are against **true pre-patch stock Qwen4-35B-A3B** (`freriadoc/Avalon` `224c47c` built *before* any looping code was patched in). Where the patched-engine `T=1` speed probe (loop-patched binary with `LLAMA_LOOP_ADAPTER` unset) is shown, it is explicitly labeled separately so it is never confused with true stock.
- **Model & quant**: `unsloth/Qwen4-35B-A3B-GGUF` `UD-Q4_K_XL` + `mtp-Qwen4-35B-A3B-Q8_0.gguf` (`n_max=2`) + `mmproj-F16.gguf` at 131,072 context (`-ctk q8_0 -ctv q4_0`, `-b 4096 -ub 4096`).
- **Agent harness**: DeepSeek Harness (DSH), medium effort, 90-minute (5,400 s) wall-clock cap per task.

### Stage 0: Speed & Sanity Sweep (`results/stage0-*.jsonl`)

| Config | Eff. layers | Short tg | Fresh 4K pp / tg | Fresh 16K pp / tg | Follow-up 16K TTFT / tg | `think-len` (10/10) |
|---|---:|---:|---:|---:|---:|---:|
| **True stock Qwen4** (`224c47c`, pre-patch) | 40 | **115.5** | **2,639 / 97.8** | **2,694 / 97.7** | **0.25 s / 120.4** | — |
| *Patched engine `T=1` (loop mod built in, adapter unset)* | *40* | *111.9* | *2,404 / 93.9* | *2,660 / 104.8* | *0.24 s / 119.7* | *5,619 tok (47s)* |
| **`T=2`** | 56 | **93.1** | 1,784 / 76.5 | 1,833 / 73.7 | 0.37 s / 86.6 | 6,031 tok (65s) |
| **`T=3`** | 72 | **71.5** | 1,384 / 60.8 | 1,421 / 62.1 | 0.49 s / 75.1 | 6,037 tok (81s) |
| **`T=3 + LoopCD` (`ω=0.15`, `ref=first`)** | 72 | **70.1** | 1,373 / 61.8 | 1,417 / 63.2 | 0.49 s / 75.8 | 6,558 tok (86s) |
| **`T=4`** (extrapolated past `max_trained_passes=3`) | 88 | **61.0** | 1,113 / 52.1 | 1,149 / 51.9 | 0.63 s / 65.3 | 6,322 tok (99s) |

### Stage 1: Agentic Fast-Pass (`results/stage1-dsh-fast-pass.jsonl`, `n = 1` per cell)

| Arm | `sheet-engine` (238 checks) | `sql-playground` (257 checks) | `watermill` (visual + auto capture) |
|---|---:|---:|---|
| **True stock Qwen4** (pre-patch `224c47c`) | **0.7311** (174/238, 56m, 145 steps) | **0.9027** (232/257, 57m, 126 steps) | 90m cap; clean overview, **camera key `1` blacked out views `05`–`20`** |
| **`T=2`** | **0.7773** (185/238, 71m, 132 steps) | **0.0000** (0/257, 90m cap, 124 steps)* | — |
| **`T=3`** | **0.7605** (181/238, 90m cap, 106 steps) | **0.0000** (0/257, 90m cap, 64 steps)* | — |
| **`T=3 + LoopCD` (`ω=0.15`)** | **0.8908** (212/238, 82m, 116 steps) | **0.0000** (0/257, 90m cap, 95 steps)* | 90m cap (66 steps); **0 JS err, all 20 views clean** (no key-1 blackout) |
| **`T=4`** | **0.7143** (170/238, 81m, 119 steps) | — | — |
| **`T=2` unconstrained tool grammar** (`LLAMA_NO_TOOL_GRAMMAR=1`) | **0.6176** (`turn-failed` at step 62, 39m — streaming tool-call diff error) | — | — |

*\*All three looped `sql-playground` runs timed out without creating `src/engine.js`: each downloaded/inspected SQLite's C source tree (`/tmp/sqlitesrc`, `/tmp/sqlite-master/src`) and spent all 90 minutes reverse-engineering `FpDecode`, `Fp10Convert2`, `OP_MakeRecord`, and `sqlite3VdbeIntegerAffinity` via 59–111 `bash` calls.*

---

## How Each Test Works & Potential Weak Points

### Stage 0 — Serving Correctness & Speed (`stage0/`)

1. **`stage0/smoke.py`** — Six binary pass/fail serving checks:
   - `think`: arithmetic word problem with thinking enabled; verifies `reasoning_content` is non-empty and the final line contains `7`.
   - `nothink`: factual question with `enable_thinking=false`; verifies no reasoning leaks and answer is concise (`Canberra`).
   - `tools`: multi-turn streamed function call (`get_parcel_status`); verifies valid JSON `tool_calls`, no leaked `<tool_call>` markup, and final answer uses the returned tool payload.
   - `vision`: sends `stage0/assets/code-sample.png` as a base64 `image_url` and checks that the model reads both `src/router.ts` and `dispatch_batch`.
   - `json`: asks for strict JSON-only output (no markdown fences) with 3 typed keys.
   - `needle`: embeds a random 6-hex code at 70% depth inside a ~60K-token synthetic technical haystack to test long-context retrieval through sparse attention / GDN recurrent states.
   - **Potential weak points**:
     - Purely a *serving sanity gate* — every check is trivially easy for a working model and gives zero signal on coding/reasoning quality.
     - Single-needle retrieval in a repetitive synthetic haystack is much easier than real multi-file code comprehension; passing `needle` does not guarantee coherent reasoning at 60K context.
     - The `tools` check only tests one simple single-argument call, so it did *not* catch the mid-session streaming diff failure we later hit with `LLAMA_NO_TOOL_GRAMMAR=1`.

2. **`stage0/probe.py`** — Engine-agnostic throughput & TTFT probe:
   - Runs a warmup, then `short` (512 greedy tokens, thinking off, ×3), `fresh-4096` / `fresh-16384` (nonce-prefixed to defeat KV prefix caching, ×2 each), and `follow-4096` / `follow-16384` (reuses the prefix for cached TTFT). Records both client-side SSE timings and llama.cpp `timings` (including MTP draft acceptance).
   - **Potential weak points**:
     - Measures greedy, thinking-off decode on synthetic prose — real agentic sessions with thinking on, tool calls, and 60K–100K context have different MTP acceptance rates and GPU expert cache hit rates.
     - Synthetic corpus has slightly different token/char ratios across tokenizers (`~3.5 chars/tok` estimate); always read actual `prompt_tokens` from the JSONL output.

3. **`stage0/think-len.py`** — Reasoning-length sanity check:
   - Runs 10 classic competition-style integer-answer math problems with thinking ON under the server's default sampling, recording accuracy, completion tokens, reasoning characters, and wall time.
   - **Potential weak points**:
     - **Saturated on modern 35B+ reasoning models** (all 5 configs scored 10/10), so it cannot rank model intelligence.
     - Only 10 problems at `n=1`; token counts have noticeable run-to-run variance under non-greedy sampling. Useful mainly to detect broken looping (rambling/collapse) and rough verbosity shifts.

### Stage 1 — Agentic Engineering Tasks (`tasks/`)

4. **`tasks/sheet-engine`** — Spreadsheet engine & browser app (`238` hidden checks via `bun`):
   - **How it works**: The agent gets a starter repo (`workspace/`) with `README.md`, `docs/ENGINE-API.md`, and a small smoke script, and must implement a zero-dependency ES-module Excel/Sheets-compatible calculation engine (`src/engine.js`) plus a simple browser grid UI. `grade.sh` runs `hidden/grade.py` under a 6 GiB memory cap against 238 hidden behavioral tests (formula evaluation, relative/absolute refs, ranges, 40+ Excel functions, copy/cut/paste ref rewriting, row/col insert/delete, sorting, undo/redo, CSV, save/load, error propagation).
   - **Potential weak points**:
     - **Spec ambiguity by design**: Excel/Sheets edge cases (e.g. coercion rules, `VLOOKUP` approximate match, `COUNTIF` wildcards, circular refs) are intentionally not exhaustively enumerated in `PROMPT.md`, so scores partly reflect how closely a model's priors match Excel conventions.
     - **Single-score sensitivity**: A structural bug in one core helper (e.g. range parser or dependency graph) can drop dozens of checks at once, amplifying `n=1` variance.
     - **Harness & timeout coupling**: 90 minutes is tight for slower engines (~60–70 tok/s); timeouts penalize verbose thinkers even when their code quality is high.

5. **`tasks/sql-playground`** — Pure-JS SQLite-compatible query engine (`257` hidden checks via `bun`):
   - **How it works**: The agent gets a starter repo (`workspace/`) with `docs/ENGINE-API.md`, `samples/shop.sql`, and `scripts/smoke.js`, and must implement a zero-dependency, no-WASM ES-module SQL engine (`src/engine.js`) matching real SQLite semantics, plus a simple browser UI. `grade.sh` runs 257 hidden checks covering DDL, constraints, DML, joins, `GROUP BY`/`HAVING`, subqueries, `UNION`, transactions, and SQLite functions/affinity.
   - **Potential weak points**:
     - **All-or-nothing cliff on `src/engine.js`**: If an agent gets stuck researching or building helper modules without exporting `src/engine.js` before the 90m cap (as all 3 looped runs did), it scores `0.0000` regardless of how much partial work it did.
     - **Environment temptation**: If `sqlite3` or internet/source access is available in the agent's sandbox, perfectionist models may spend their entire budget probing SQLite edge cases instead of shipping an MVP first. (Running in a network-isolated sandbox is worth testing in future rounds!)
     - **Same `n=1` variance caveat**: Especially on greenfield tasks, early architectural choices heavily determine whether the agent finishes inside 90 minutes.

6. **`tasks/watermill`** — 1-shot 3D WebGL diorama (`three.js`, 20 automated Chromium captures + rubric):
   - **How it works**: From an empty workspace, the agent builds a procedural Three.js cutaway diorama of a working watermill (no external textures/models) with orbit/zoom, day/night toggle (`N`), 4 close-up camera keys (`1`–`4`), overview (`0`), and a `window.__view` hook. `tools/capture.mjs` drives headless Chromium through `tasks/watermill/capture.json` to capture 20 fixed/interactive/day/night PNGs and record JS console errors and uncaught exceptions. Humans (or a blind judge) inspect the 20 PNGs against `tasks/watermill/RUBRIC.md`.
   - **Potential weak points**:
     - **Subjective visual grading**: Only console errors, exceptions, and broken camera hooks (like black frames) are objective; aesthetic craft and modeling detail depend on human/judge review.
     - **Software WebGL / headless Chromium quirks**: Capture speed and shader rendering can vary by GPU/SwiftShader setup; heavy procedural geometry can hit Chromium's per-step capture timeout.
     - **No hard stop signal**: Because "lavishly detailed" is open-ended, thorough agents frequently polish until the 90-minute cap even when the scene was already complete at minute 45.

---

## Turnkey Reproduction (For Humans & Coding Agents)

See **[AGENTS.md](AGENTS.md)** for a compact agent-ready checklist.

### Requirements
- **Python 3.10+** (stdlib only — no `pip install` needed for Stage 0 or `run-eval.py`)
- **`bun`** (for `tasks/sheet-engine/grade.sh` and `tasks/sql-playground/grade.sh`)
- **`node` + Playwright Chromium** (optional — only needed for `watermill` automated screenshots)

### 1. Run Stage 0 (smoke + throughput probe + think-len)
```bash
python3 run-eval.py stage0 \
  --url http://127.0.0.1:8080 \
  --label my-model \
  --out-dir ./my-stage0-results
```

### 2. Run a Stage 1 Task with Any Coding Agent (End-to-End)
> **Anti-contamination rule**: Always pass a `--ws` path *outside* this repo so your evaluated agent cannot read `tasks/*/hidden/`.

```bash
# Example: sheet-engine with a 90-minute cap
python3 run-eval.py run sheet-engine \
  --ws /tmp/eval-sheet \
  --timeout 5400 \
  --agent-cmd 'your-agent-cli --cwd {ws} --prompt-file {prompt}'
```

Or run each step manually:
```bash
# Prepare fresh workspace and print the exact prompt
python3 run-eval.py prepare sql-playground --ws /tmp/eval-sql --print-prompt

# ... run your agent inside /tmp/eval-sql ...

# Grade finished workspace (last stdout line is always JSON)
python3 run-eval.py grade sql-playground --ws /tmp/eval-sql
```

### 3. Capture `watermill` Screenshots
```bash
python3 run-eval.py prepare watermill --ws /tmp/eval-watermill --print-prompt
# ... run your agent inside /tmp/eval-watermill ...
python3 run-eval.py capture watermill --ws /tmp/eval-watermill --out /tmp/eval-watermill-shots
```
Check `/tmp/eval-watermill-shots/page.json` for JS exceptions and inspect the 20 PNGs against `tasks/watermill/RUBRIC.md`.

---

## Repository Layout

```text
├── README.md                  # Results, caveats, test mechanics & weak points
├── AGENTS.md                  # Compact instructions for other people's coding agents
├── run-eval.py                # Turnkey CLI (stage0 / prepare / grade / capture / run)
├── stage0/
│   ├── smoke.py               # 6 serving-correctness checks
│   ├── probe.py               # Short / 4K / 16K prefill & decode throughput probe
│   ├── think-len.py           # 10-problem reasoning-length & accuracy sanity check
│   └── assets/code-sample.png # Synthetic code screenshot for vision check
├── tasks/
│   ├── sheet-engine/          # Starter workspace, PROMPT.md, hidden/ (238 checks), grade.sh
│   ├── sql-playground/        # Starter workspace, PROMPT.md, hidden/ (257 checks), grade.sh
│   └── watermill/             # PROMPT.md, RUBRIC.md, capture.json
├── tools/
│   └── capture.mjs            # Headless Chromium WebGL screenshot script for watermill
└── results/                   # Sanitized JSONLs of our n=1 runs
```
