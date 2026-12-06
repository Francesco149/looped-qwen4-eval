# Agent Guide (`looped-qwen4-eval`)

This repository is designed to be turnkey for coding agents to run and reproduce.

## Prerequisites
- Python 3.10+ (stdlib only for Stage 0 and `run-eval.py`)
- `bun` (used by `tasks/sheet-engine/grade.sh` and `tasks/sql-playground/grade.sh`)
- `node` + Playwright Chromium (only needed if running `tools/capture.mjs` for `watermill`)
- An OpenAI-compatible inference server (e.g. `http://127.0.0.1:8080`)

## Quick Reproduction Steps

1. **Stage 0 (serving correctness + speed + reasoning length, ~5-10 min)**:
   ```bash
   python3 run-eval.py stage0 --url http://127.0.0.1:8080 --label my-model --out-dir ./my-results
   ```
2. **Stage 1 — `sheet-engine` or `sql-playground` (auto-graded)**:
   - Prepare a fresh workspace outside this repo so the tested agent cannot see `tasks/*/hidden/`:
     ```bash
     python3 run-eval.py prepare sheet-engine --ws /tmp/eval-sheet --print-prompt
     ```
   - Point your target coding agent at `/tmp/eval-sheet` with the prompt from `tasks/sheet-engine/PROMPT.md` (90-minute wall cap recommended).
   - **Important**: Do NOT give the evaluated agent read access to `tasks/*/hidden/`.
   - Grade the finished workspace:
     ```bash
     python3 run-eval.py grade sheet-engine --ws /tmp/eval-sheet
     ```
   - The final line of stdout is always a JSON object containing `score`, `passed`, `total`, `resolved`, and per-group breakdowns.
3. **Stage 1 — `watermill` (visual + WebGL capture)**:
   ```bash
   python3 run-eval.py prepare watermill --ws /tmp/eval-watermill --print-prompt
   # ... run your agent in /tmp/eval-watermill ...
   python3 run-eval.py capture watermill --ws /tmp/eval-watermill --out /tmp/eval-watermill-shots
   ```
   Inspect the 20 captured PNGs and `page.json` against `tasks/watermill/RUBRIC.md`.

## End-to-End One-Liner (Any CLI Agent)
```bash
python3 run-eval.py run sheet-engine \
  --ws /tmp/eval-sheet \
  --timeout 5400 \
  --agent-cmd 'your-agent --cwd {ws} --prompt-file {prompt}'
```
