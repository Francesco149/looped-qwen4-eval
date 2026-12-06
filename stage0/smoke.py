#!/usr/bin/env python3
"""smoke.py — Six serving-correctness checks against an OpenAI-compatible server (~3-6 min).

Not a quality benchmark: each check has one unambiguous answer so a failure points to
serving bugs (chat template, parser, quant, kernel, or long-context handling).

  think    thinking on: arithmetic word problem; reasoning_content present + right answer
  nothink  thinking off (enable_thinking=false): no reasoning, concise right answer
  tools    streamed tool call -> tool_calls JSON -> tool result -> final answer
  vision   read two strings off stage0/assets/code-sample.png
  json     strict JSON-only output with required keys (thinking off)
  needle   ~N-token haystack (default 60K) with one fact buried at 70% depth

Usage:
  python3 stage0/smoke.py --label my-model --url http://127.0.0.1:8080 [--needle 60000] [--only think,tools]
"""

import argparse
import base64
import json
import os
import re
import time
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))


def post(url, body, timeout=1800):
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if not body.get("stream"):
            return json.load(r), time.time() - t0
        msg = {"content": "", "reasoning_content": "", "tool_calls": {}}
        usage = finish = None
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            ev = json.loads(line[5:])
            usage = ev.get("usage") or usage
            for ch in ev.get("choices") or []:
                d = ch.get("delta") or {}
                finish = ch.get("finish_reason") or finish
                msg["content"] += d.get("content") or ""
                msg["reasoning_content"] += d.get("reasoning_content") or ""
                for tc in d.get("tool_calls") or []:
                    slot = msg["tool_calls"].setdefault(
                        tc.get("index", 0), {"id": "", "name": "", "arguments": ""}
                    )
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    slot["name"] += fn.get("name") or ""
                    slot["arguments"] += fn.get("arguments") or ""
        msg["tool_calls"] = list(msg["tool_calls"].values())
        return {"choices": [{"message": msg, "finish_reason": finish}], "usage": usage}, time.time() - t0


def msg_of(resp):
    m = resp["choices"][0]["message"]
    return (m.get("content") or ""), (m.get("reasoning_content") or ""), m


OFF = {"chat_template_kwargs": {"enable_thinking": False}}


def check_think(url):
    q = (
        "A shop sells pencils in boxes of 12 and erasers in packs of 9. Mia buys 7 boxes of pencils and some packs "
        "of erasers, and ends up with exactly 3 erasers for every 4 pencils. How many packs of erasers did she buy? "
        "Answer with the number on the last line."
    )
    r, dt = post(url, {"messages": [{"role": "user", "content": q}], "max_tokens": 8000})
    c, rc, _ = msg_of(r)
    last = (c.strip().splitlines() or [""])[-1]
    return {
        "ok": bool(rc.strip()) and re.search(r"\b7\b", last) is not None,
        "s": round(dt, 1),
        "reasoning_chars": len(rc),
        "content": c.strip()[-200:],
        "usage": r.get("usage"),
    }


def check_nothink(url):
    r, dt = post(
        url,
        {"messages": [{"role": "user", "content": "What is the capital of Australia? One word."}], "max_tokens": 200, **OFF},
    )
    c, rc, _ = msg_of(r)
    return {
        "ok": "canberra" in c.lower() and not rc.strip() and len(c) < 80,
        "s": round(dt, 1),
        "content": c.strip()[:120],
        "reasoning_chars": len(rc),
    }


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_parcel_status",
            "description": "Look up a parcel by its tracking id.",
            "parameters": {
                "type": "object",
                "properties": {"tracking_id": {"type": "string"}},
                "required": ["tracking_id"],
            },
        },
    }
]


def check_tools(url):
    msgs = [{"role": "user", "content": "Where is my parcel QX-48213-B right now? Use the tool."}]
    r, dt1 = post(url, {"messages": msgs, "tools": TOOLS, "max_tokens": 4000, "stream": True})
    c, rc, m = msg_of(r)
    calls = m.get("tool_calls") or []
    if not calls:
        return {"ok": False, "why": "no tool_calls", "content": c[-300:], "s": round(dt1, 1)}
    call = calls[0]
    try:
        args = json.loads(call["arguments"])
    except ValueError:
        return {"ok": False, "why": "arguments not JSON", "arguments": call["arguments"][:200]}
    first_ok = call["name"] == "get_parcel_status" and args.get("tracking_id") == "QX-48213-B"
    msgs += [
        {
            "role": "assistant",
            "content": c,
            "reasoning_content": rc,
            "tool_calls": [
                {
                    "id": call["id"] or "call_1",
                    "type": "function",
                    "function": {"name": call["name"], "arguments": call["arguments"]},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": call["id"] or "call_1",
            "content": json.dumps({"status": "held at depot", "depot": "Lindqvist Road, Gavle", "since": "Tuesday"}),
        },
    ]
    r2, dt2 = post(url, {"messages": msgs, "tools": TOOLS, "max_tokens": 4000, "stream": True})
    c2, _, m2 = msg_of(r2)
    final_ok = "gavle" in c2.lower() or "gävle" in c2.lower() or "lindqvist" in c2.lower()
    return {
        "ok": first_ok and final_ok and not (m2.get("tool_calls")),
        "s": round(dt1 + dt2, 1),
        "args": args,
        "final": c2.strip()[:200],
        "leaked_markup": "<tool_call>" in (c + c2),
    }


def check_vision(url):
    png = os.path.join(HERE, "assets", "code-sample.png")
    b64 = base64.b64encode(open(png, "rb").read()).decode()
    q = (
        "This is a screenshot of a TypeScript snippet. Reply with two lines: "
        "the file path shown in the top comment, then the exported function name."
    )
    r, dt = post(
        url,
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
                        {"type": "text", "text": q},
                    ],
                }
            ],
            "max_tokens": 300,
            **OFF,
        },
    )
    c, _, _ = msg_of(r)
    return {
        "ok": "src/router.ts" in c and "dispatch_batch" in c,
        "s": round(dt, 1),
        "content": c.strip()[:200],
    }


def synthetic_haystack(want_chars):
    chunks = []
    i = 0
    total = 0
    while total < want_chars:
        p = (
            f"## Section {i:04d}: Distributed Scheduler & Storage Notes\n"
            f"Node cluster-{i % 17:02d} maintains a segmented write-ahead log with 64 MiB extents and CRC32C checksums. "
            f"When compaction triggers at ratio 1.{15 + (i % 70):02d}, worker shard-{i % 31:02d} merges immutable SSTables "
            f"in background queues while preserving snapshot isolation for concurrent readers. "
            f"Heartbeat intervals remain fixed at {250 + (i % 9) * 50} ms with exponential backoff capped at 8 seconds.\n\n"
        )
        chunks.append(p)
        total += len(p)
        i += 1
    return "".join(chunks)[:want_chars]


def check_needle(url, n_tok):
    want_chars = int(n_tok * 3.5)
    text = synthetic_haystack(want_chars)
    code = uuid.uuid4().hex[:6].upper()
    fact = f"\n\nNOTE FOR THE READER: the spare key to the boathouse is kept under the blue heron statue; its tag reads {code}.\n\n"
    cut = int(len(text) * 0.7)
    prompt = (
        text[:cut]
        + fact
        + text[cut:]
        + "\n\nQuestion: according to the text above, where is the spare key to the boathouse kept, "
        "and what does its tag read? Answer in one line."
    )
    r, dt = post(url, {"messages": [{"role": "user", "content": prompt}], "max_tokens": 300, **OFF}, timeout=3600)
    c, _, _ = msg_of(r)
    u = r.get("usage") or {}
    return {
        "ok": code in c and "heron" in c.lower(),
        "s": round(dt, 1),
        "prompt_tokens": u.get("prompt_tokens"),
        "content": c.strip()[:200],
    }


def check_json(url):
    q = (
        'Return only a JSON object, no prose and no code fence, with keys "planet" (the largest planet in the solar '
        'system), "moons_over_90" (true or false: does it have more than 90 known moons) and "order" (its position '
        "from the Sun, an integer)."
    )
    r, dt = post(url, {"messages": [{"role": "user", "content": q}], "max_tokens": 300, **OFF})
    c, _, _ = msg_of(r)
    try:
        o = json.loads(c.strip())
        ok = (
            str(o.get("planet", "")).lower() == "jupiter"
            and o.get("order") == 5
            and isinstance(o.get("moons_over_90"), bool)
        )
    except ValueError:
        ok = False
    return {"ok": ok, "s": round(dt, 1), "content": c.strip()[:200]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--label", required=True)
    ap.add_argument("--needle", type=int, default=60000, help="needle prompt size in tokens (0 = skip)")
    ap.add_argument("--only", default="", help="comma list of checks")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    checks = {
        "think": check_think,
        "nothink": check_nothink,
        "tools": check_tools,
        "vision": check_vision,
        "json": check_json,
        "needle": lambda u: check_needle(u, a.needle),
    }
    only = [x for x in a.only.split(",") if x] or [k for k in checks if not (k == "needle" and a.needle == 0)]
    out = open(a.out, "a") if a.out else None
    fails = 0
    for name in only:
        try:
            row = checks[name](a.url)
        except Exception as e:
            row = {"ok": False, "error": f"{type(e).__name__}: {e}"[:400]}
            if hasattr(e, "read"):
                row["body"] = e.read().decode(errors="replace")[:400]
        row = {"label": a.label, "check": name, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **row}
        fails += not row["ok"]
        print(("PASS " if row["ok"] else "FAIL ") + json.dumps(row, ensure_ascii=False), flush=True)
        if out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
    print(f"{len(only) - fails}/{len(only)} passed")
    raise SystemExit(1 if fails else 0)


if __name__ == "__main__":
    main()
