#!/usr/bin/env python3
"""run-eval.py — Turnkey CLI to reproduce the looped-qwen4-eval suite with any server or coding agent.

Subcommands:
  stage0   Run Stage 0 serving checks (smoke.py, probe.py, think-len.py) against an OpenAI-compatible server.
  prepare  Create a fresh task workspace directory and print/write the exact task prompt.
  grade    Run the hidden test suite (sheet-engine or sql-playground) against a finished workspace.
  capture  Serve a finished watermill workspace locally and capture the 20 Chromium WebGL screenshots.
  run      End-to-end: prepare workspace -> invoke your agent command -> grade or capture.

Examples:
  python3 run-eval.py stage0 --url http://127.0.0.1:8080 --label qwen4-t3-cd
  python3 run-eval.py prepare sheet-engine --ws /tmp/eval-sheet
  python3 run-eval.py grade sheet-engine --ws /tmp/eval-sheet
  python3 run-eval.py capture watermill --ws /tmp/eval-watermill --out /tmp/eval-watermill-shots
  python3 run-eval.py run sheet-engine --ws /tmp/eval-sheet \\
      --agent-cmd 'my-agent --cwd {ws} --prompt-file {prompt}'
"""

import argparse
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TASKS = ("sheet-engine", "sql-playground", "watermill")


def cmd_stage0(args):
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    steps = [
        (
            "smoke",
            [
                sys.executable,
                str(ROOT / "stage0" / "smoke.py"),
                "--url",
                args.url,
                "--label",
                args.label,
                "--needle",
                str(args.needle),
                "--out",
                str(out_dir / "smoke.jsonl"),
            ],
        ),
        (
            "probe",
            [
                sys.executable,
                str(ROOT / "stage0" / "probe.py"),
                "--url",
                args.url,
                "--label",
                args.label,
                "--think-off",
                args.think_off,
                "--out",
                str(out_dir / "probe.jsonl"),
            ],
        ),
        (
            "think-len",
            [
                sys.executable,
                str(ROOT / "stage0" / "think-len.py"),
                "--url",
                args.url,
                "--label",
                args.label,
                "--out",
                str(out_dir / "think-len.jsonl"),
            ],
        ),
    ]
    only = set(args.only.split(",")) if args.only else {"smoke", "probe", "think-len"}
    rc = 0
    for name, cmd in steps:
        if name not in only:
            continue
        print(f"\n=== Stage 0: {name} ===", flush=True)
        r = subprocess.run(cmd)
        if r.returncode != 0:
            rc = r.returncode
    return rc


def prepare_workspace(task, ws_path: Path, force: bool = False):
    task_dir = ROOT / "tasks" / task
    if ws_path.exists():
        if not force:
            raise SystemExit(f"Workspace already exists: {ws_path} (pass --force to overwrite)")
        shutil.rmtree(ws_path)
    src_ws = task_dir / "workspace"
    if src_ws.exists():
        shutil.copytree(src_ws, ws_path)
    else:
        ws_path.mkdir(parents=True, exist_ok=True)
    prompt_src = task_dir / "PROMPT.md"
    return prompt_src


def cmd_prepare(args):
    ws = Path(args.ws).resolve()
    prompt_src = prepare_workspace(args.task, ws, force=args.force)
    print(f"Prepared {args.task} workspace at: {ws}")
    print(f"Prompt file: {prompt_src}")
    if args.print_prompt:
        print("\n--- PROMPT ---\n" + prompt_src.read_text())
    return 0


def cmd_grade(args):
    if args.task == "watermill":
        raise SystemExit("watermill is visually graded — use `run-eval.py capture watermill --ws ... --out ...`")
    grade_sh = ROOT / "tasks" / args.task / "grade.sh"
    ws = Path(args.ws).resolve()
    r = subprocess.run(["bash", str(grade_sh), str(ws)], text=True)
    return r.returncode


def start_static_server(ws: Path):
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(ws), **kw)

        def log_message(self, format, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def cmd_capture(args):
    if args.task != "watermill":
        raise SystemExit("capture is only used for watermill")
    ws = Path(args.ws).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    spec = ROOT / "tasks" / "watermill" / "capture.json"
    srv, port = start_static_server(ws)
    try:
        url = f"http://127.0.0.1:{port}/"
        cmd = ["node", str(ROOT / "tools" / "capture.mjs"), url, str(spec), str(out)]
        print(f"Capturing {url} -> {out}", flush=True)
        r = subprocess.run(cmd)
        return r.returncode
    finally:
        srv.shutdown()


def cmd_run(args):
    ws = Path(args.ws).resolve()
    prompt_src = prepare_workspace(args.task, ws, force=args.force)
    cmd_str = args.agent_cmd.format(ws=str(ws), prompt=str(prompt_src), task=args.task)
    print(f"Running agent ({args.task}, timeout={args.timeout}s):\n  {cmd_str}", flush=True)
    t0 = time.monotonic()
    timed_out = False
    try:
        r = subprocess.run(cmd_str, shell=True, cwd=str(ws), timeout=args.timeout)
        agent_rc = r.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        agent_rc = 124
    wall = round(time.monotonic() - t0, 1)
    print(f"\nAgent finished: rc={agent_rc}, timed_out={timed_out}, wall_s={wall}", flush=True)

    if args.task in ("sheet-engine", "sql-playground"):
        grade_sh = ROOT / "tasks" / args.task / "grade.sh"
        gr = subprocess.run(["bash", str(grade_sh), str(ws)], capture_output=True, text=True)
        print(gr.stdout.strip())
        if gr.stderr.strip():
            print(gr.stderr.strip(), file=sys.stderr)
        return gr.returncode
    else:
        out = Path(args.out or (str(ws) + "-capture")).resolve()
        ns = argparse.Namespace(task=args.task, ws=str(ws), out=str(out))
        return cmd_capture(ns)


def main():
    ap = argparse.ArgumentParser(description="Turnkey runner for looped-qwen4-eval")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p0 = sub.add_parser("stage0", help="Run Stage 0 smoke, throughput probe, and think-len")
    p0.add_argument("--url", default="http://127.0.0.1:8080")
    p0.add_argument("--label", required=True)
    p0.add_argument("--needle", type=int, default=60000)
    p0.add_argument("--think-off", default="kwargs")
    p0.add_argument("--only", default="", help="comma subset of smoke,probe,think-len")
    p0.add_argument("--out-dir", default="out-stage0")
    p0.set_defaults(func=cmd_stage0)

    pp = sub.add_parser("prepare", help="Create a fresh workspace for a Stage 1 task")
    pp.add_argument("task", choices=TASKS)
    pp.add_argument("--ws", required=True)
    pp.add_argument("--force", action="store_true")
    pp.add_argument("--print-prompt", action="store_true")
    pp.set_defaults(func=cmd_prepare)

    pg = sub.add_parser("grade", help="Grade a finished sheet-engine or sql-playground workspace")
    pg.add_argument("task", choices=("sheet-engine", "sql-playground"))
    pg.add_argument("--ws", required=True)
    pg.set_defaults(func=cmd_grade)

    pc = sub.add_parser("capture", help="Capture 20 WebGL views of a finished watermill workspace")
    pc.add_argument("task", choices=("watermill",))
    pc.add_argument("--ws", required=True)
    pc.add_argument("--out", required=True)
    pc.set_defaults(func=cmd_capture)

    pr = sub.add_parser("run", help="End-to-end prepare -> agent -> grade/capture")
    pr.add_argument("task", choices=TASKS)
    pr.add_argument("--ws", required=True)
    pr.add_argument("--agent-cmd", required=True, help="Shell command with {ws}, {prompt}, {task} placeholders")
    pr.add_argument("--timeout", type=int, default=5400, help="Wall-clock cap in seconds (default 5400 = 90m)")
    pr.add_argument("--out", default=None, help="Capture output dir (watermill only)")
    pr.add_argument("--force", action="store_true")
    pr.set_defaults(func=cmd_run)

    args = ap.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
