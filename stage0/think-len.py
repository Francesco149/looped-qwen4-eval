#!/usr/bin/env python3
"""think-len.py — Reasoning-length and accuracy sanity check (10 integer-answer math problems).

Sanity check for looped adapters: measures whether looping produces coherent reasoning
and accurate answers rather than rambling or broken recurrence. Not a statistically powered
benchmark on its own (10 easy/medium problems, n=1).

Usage:
  python3 stage0/think-len.py --label my-model --url http://127.0.0.1:8080 [--out results.jsonl]
"""
import argparse
import json
import re
import time
import urllib.request

PROBLEMS = [
    ("What is the remainder when 7^100 is divided by 13?", 9),
    ("How many positive divisors does 2^4 * 3^3 * 5^2 have?", 60),
    ("Find the sum of all positive integers n for which n^2 - 19n + 99 is a perfect square.", 38),
    ("How many trailing zeros does 100! have?", 24),
    ("How many ordered pairs of positive integers (x, y) satisfy 1/x + 1/y = 1/12?", 15),
    ("What is the smallest positive integer n such that n! is divisible by 10^10?", 45),
    ("In how many ways can a 2 x 10 board be tiled with 1 x 2 dominoes?", 89),
    ("What are the last two digits of 3^2026? Answer with the two-digit number.", 29),
    ("How many integers from 1 to 1000 inclusive are divisible by 3 or 5 but not by 7?", 401),
    ("How many subsets of {1, 2, ..., 10} (including the empty set) contain no two consecutive integers?", 144),
]
SUFFIX = "\n\nGive the final answer as a single integer on the last line, in the form: ANSWER: <integer>"


def ask(url, q, max_tokens):
    body = {
        "model": "x",
        "messages": [{"role": "user", "content": q + SUFFIX}],
        "max_tokens": max_tokens,
        "stream": False,
    }
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=1800) as r:
        resp = json.load(r)
    return resp, time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--max-tokens", type=int, default=12000)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    rows = []
    for i, (q, ans) in enumerate(PROBLEMS):
        resp, wall = ask(a.url, q, a.max_tokens)
        msg = resp["choices"][0]["message"]
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
        m = re.findall(r"ANSWER:\s*\**\s*(-?\d+)", content)
        got = int(m[-1]) if m else None
        usage = resp.get("usage", {})
        det = usage.get("completion_tokens_details") or {}
        row = {
            "label": a.label,
            "i": i,
            "expected": ans,
            "got": got,
            "ok": got == ans,
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": det.get("reasoning_tokens"),
            "reasoning_chars": len(reasoning),
            "wall_s": round(wall, 2),
            "finish": resp["choices"][0].get("finish_reason"),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        rows.append(row)
        print(json.dumps(row), flush=True)
        if a.out:
            with open(a.out, "a") as fh:
                fh.write(json.dumps(row) + "\n")
    ok = sum(r["ok"] for r in rows)
    ct = sum(r["completion_tokens"] or 0 for r in rows)
    rc = sum(r["reasoning_chars"] for r in rows)
    wall = sum(r["wall_s"] for r in rows)
    print(f"{a.label}: {ok}/{len(rows)} correct, {ct} completion tokens, {rc} reasoning chars, {wall:.0f} s")


if __name__ == "__main__":
    main()
