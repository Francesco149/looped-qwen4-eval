#!/usr/bin/env python3
"""probe.py — Engine-agnostic throughput probe for OpenAI-compatible servers.

Measures:
  short     short prompt, 512 greedy tokens, thinking off, xN (warm)    -> decode tok/s
  fresh-N   fresh N-token prompt (nonce defeats prefix cache), 128 tok  -> prefill tok/s
  follow-N  same fresh-N prompt + 1 follow-up turn (prefix reused)      -> cached TTFT & decode

Usage:
  python3 stage0/probe.py --label my-model --url http://127.0.0.1:8080 --think-off kwargs
"""

import argparse
import glob
import json
import os
import statistics
import sys
import time
import urllib.request
import uuid


def synthetic_corpus(min_chars=300_000):
    parts = []
    total = 0
    i = 0
    while total < min_chars:
        block = (
            f"===== module_{i:03d}/engine.md\n"
            f"# Subsystem {i:03d}: Query Planner & Execution Graph\n"
            f"Component service-{i % 23:02d} manages partitioned index segments across {4 + (i % 12)} shards. "
            f"Operators execute in vectorized batches of {512 * (1 + i % 4)} rows using arena allocators to avoid "
            f"per-tuple heap churn. Checkpoints flush dirty pages every {15 + (i % 45)} seconds via direct I/O.\n\n"
        )
        parts.append(block)
        total += len(block)
        i += 1
    return "\n".join(parts)


def corpus(root=None):
    if root:
        files = sorted(
            f for ext in ("cpp", "cu", "cuh", "h", "py", "js", "ts", "md")
            for f in glob.glob(f"{root}/**/*.{ext}", recursive=True)
        )
        if files:
            text = []
            for f in files:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    text.append(f"===== {os.path.relpath(f, root)}\n{fh.read()}")
            return "\n".join(text)
    return synthetic_corpus()


THINK_OFF = "kwargs"
SERVER_SAMPLING = False


def chat(url, messages, max_tokens, timeout, keep_text=False, extra=None):
    body = {
        "model": "probe",
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if not SERVER_SAMPLING:
        body.update({"temperature": 0, "top_k": 1})
    if THINK_OFF in ("effort", "both"):
        body["reasoning_effort"] = "none"
    if THINK_OFF in ("kwargs", "both"):
        body["chat_template_kwargs"] = {"enable_thinking": False}
    body.update(extra or {})
    req = urllib.request.Request(
        f"{url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.monotonic()
    t_first = t_last = None
    chunks = 0
    usage = timings = None
    text = []
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            ev = json.loads(data)
            if ev.get("usage"):
                usage = ev["usage"]
            if ev.get("timings"):
                timings = ev["timings"]
            for ch in ev.get("choices") or []:
                d = ch.get("delta") or {}
                piece = (d.get("content") or "") + (d.get("reasoning_content") or "")
                if piece:
                    now = time.monotonic()
                    t_first = t_first or now
                    t_last = now
                    chunks += 1
                    text.append(piece)
    t_end = time.monotonic()
    ptok = (usage or {}).get("prompt_tokens")
    ctok = (usage or {}).get("completion_tokens") or chunks
    ttft = (t_first - t0) if t_first else None
    span = (t_last - t_first) if t_first and t_last and t_last > t_first else None
    row = {
        "ttft_s": round(ttft, 3) if ttft else None,
        "wall_s": round(t_end - t0, 3),
        "prompt_tokens": ptok,
        "completion_tokens": ctok,
        "chunks": chunks,
        "prefill_tps": round(ptok / ttft, 1) if ptok and ttft else None,
        "decode_tps": round((ctok - 1) / span, 1) if span and ctok > 1 else None,
        "text_head": "".join(text)[:120],
    }
    if keep_text:
        row["text"] = "".join(text)
    if timings:
        row["server"] = {
            k: round(v, 2) if isinstance(v, float) else v
            for k, v in timings.items()
            if k in ("prompt_n", "prompt_per_second", "predicted_n", "predicted_per_second",
                     "draft_n", "draft_n_accepted", "cache_n")
        }
    return row


def fresh_prompt(text, n_tokens, offset):
    n_chars = int(n_tokens * 3.5)
    start = offset % max(1, len(text) - n_chars)
    body = (text * (1 + n_chars // len(text) + 1))[start : start + n_chars]
    return (
        f"nonce {uuid.uuid4()}\n\nBelow is a slice of a systems documentation repository.\n\n{body}\n\n"
        "In two sentences, what is this repository about?"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--label", required=True)
    ap.add_argument("--short-runs", type=int, default=3)
    ap.add_argument("--fresh", default="4096,16384", help="comma list of fresh prompt sizes (tokens)")
    ap.add_argument("--fresh-runs", type=int, default=2)
    ap.add_argument("--long", type=int, default=0, help="one extra fresh prompt of this many tokens")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--out", default=None)
    ap.add_argument("--corpus", default=None, help="optional directory of source/docs for fresh prompts")
    ap.add_argument("--text-offset", type=int, default=0)
    ap.add_argument("--think-off", choices=("effort", "kwargs", "both", "none"), default="kwargs")
    ap.add_argument("--server-sampling", action="store_true")
    a = ap.parse_args()
    global THINK_OFF, SERVER_SAMPLING
    THINK_OFF = a.think_off
    SERVER_SAMPLING = a.server_sampling

    text = corpus(a.corpus)
    out = open(a.out, "a") if a.out else None
    rows = []

    def record(case, row):
        row = {"label": a.label, "case": case, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **row}
        rows.append(row)
        print(json.dumps(row), flush=True)
        if out:
            out.write(json.dumps(row) + "\n")
            out.flush()

    chat(a.url, [{"role": "user", "content": "Say hi."}], 16, a.timeout)

    story = [
        {
            "role": "user",
            "content": "Write a detailed, 600-word technical explanation of how a "
            "mixture-of-experts transformer routes tokens to experts, with a worked example.",
        }
    ]
    for _ in range(a.short_runs):
        record("short", chat(a.url, story, 512, a.timeout))

    sizes = [int(s) for s in a.fresh.split(",") if s]
    if a.long:
        sizes.append(a.long)
    off = a.text_offset
    for n in sizes:
        runs = 1 if n == a.long else a.fresh_runs
        for _ in range(runs):
            off += 7919 * 13
            msgs = [{"role": "user", "content": fresh_prompt(text, n, off)}]
            r = chat(a.url, msgs, 128, a.timeout)
            record(f"fresh-{n}", r)
        msgs = msgs + [
            {"role": "assistant", "content": r["text_head"]},
            {"role": "user", "content": "Now name three subsystems mentioned above, one line each."},
        ]
        record(f"follow-{n}", chat(a.url, msgs, 128, a.timeout))

    def med(case, key):
        v = [r[key] for r in rows if r["case"] == case and r.get(key)]
        return statistics.median(v) if v else None

    print(f"\n{a.label}")
    print(f"{'case':<14}{'TTFT s':>8}{'prefill t/s':>13}{'decode t/s':>12}{'srv decode':>12}{'MTP acc':>9}")
    for case in dict.fromkeys(r["case"] for r in rows):
        srv = [r["server"] for r in rows if r["case"] == case and r.get("server")]
        sdec = statistics.median([s["predicted_per_second"] for s in srv]) if srv else None
        acc = None
        if srv and sum(s.get("draft_n") or 0 for s in srv):
            acc = sum(s.get("draft_n_accepted") or 0 for s in srv) / sum(s.get("draft_n") or 0 for s in srv)
        f = lambda x, p=1: "-" if x is None else f"{x:.{p}f}"
        print(
            f"{case:<14}{f(med(case, 'ttft_s'), 2):>8}{f(med(case, 'prefill_tps')):>13}"
            f"{f(med(case, 'decode_tps')):>12}{f(sdec):>12}{f(acc, 2):>9}"
        )


if __name__ == "__main__":
    sys.exit(main())
