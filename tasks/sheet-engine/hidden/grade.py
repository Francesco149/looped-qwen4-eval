#!/usr/bin/env python3
"""Grader for the sheet-engine task. Called by ../grade.sh, which guarantees the JSON last line.

    grade.py <task dir> <workdir> [--seal] [--list]

Copies the workdir, restores the protected files from the pristine workspace, and drives
`src/engine.js` of the copy through every hidden check (hidden/checks/*.txt).

Where the expected values live: only in this process. A check is compiled into a list of
operations; the bun process that loads the engine gets the operations (set this, call that, read
this cell) and sends back what it read. The comparison with the expected values happens here.
Nothing under hidden/ except runner.js is copied anywhere the engine runs, and the runner is never
told a check's name or what it expects. `--seal` proves it: the checks directory is made unreadable
for as long as engine code runs.

Checks run in batches (one bun process per group, a fresh sheet per check). This process is the
watchdog: it follows the runner's progress file and the runner's CPU time, kills a runner whose
current check is over its budget, fails that one check and starts a new runner on the rest.

Human-readable detail goes to the lines before the last one; the last stdout line is the result JSON.
"""

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CPU_SECONDS = 2.0        # default budget of one check, CPU time of the runner process
RESIDENT_LIMIT = 1536 << 20  # bytes of resident memory per runner process; the watchdog kills above it
ADDRESS_SPACE = 16 << 30     # backstop for an allocation faster than the watchdog polls (virtual, so loose)
DEADLINE = 150           # seconds for all checks together
WORKERS = 3              # runner processes at a time
PROBE = 6                # checks tried first; if none of them finishes, the rest is not run
POLL = 0.01
UNDO_ALL_LIMIT = 500
TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
TIER_NAMES = {1: "plain", 2: "careful", 3: "tail"}
VERBOSE = "--verbose" in sys.argv
# Maintainers: --checks=checks-single grades the unbundled set (tools/bundle.py).
CHECKS = next((arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--checks=")), "checks")


def result(score=0.0, passed=0, total=0, resolved=False, groups=None, regressions=0, error=None):
    return {
        "score": score, "passed": passed, "total": total, "resolved": resolved,
        "groups": groups or {}, "regressions": regressions, "error": error,
    }


# --------------------------------------------------------------------------------------------
# The check files (hidden/checks/NN-group.txt). See NOTES.md "The check format".

class CheckError(Exception):
    pass


def col_name(n: int) -> str:
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def col_index(name: str) -> int:
    n = 0
    for ch in name.upper():
        n = n * 26 + ord(ch) - 64
    return n


def cells_of(rng: str) -> list[str]:
    m = re.fullmatch(r"([A-Za-z]+)(\d+)(?::([A-Za-z]+)(\d+))?", rng)
    if not m:
        raise CheckError(f"bad range {rng!r}")
    c1, r1 = col_index(m[1]), int(m[2])
    c2, r2 = (col_index(m[3]), int(m[4])) if m[3] else (c1, r1)
    return [f"{col_name(c)}{r}" for r in range(min(r1, r2), max(r1, r2) + 1)
            for c in range(min(c1, c2), max(c1, c2) + 1)]


def expand_loops(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """`for v a b` ... `end`: repeats the block for v = a..b (either direction), filling {expr}."""
    out: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        no, line = lines[i]
        if line.startswith("for "):
            _, var, a, b = line.split()
            depth, j = 1, i + 1
            while j < len(lines) and depth:
                if lines[j][1].startswith("for "):
                    depth += 1
                elif lines[j][1] == "end":
                    depth -= 1
                j += 1
            if depth:
                raise CheckError(f"line {no}: for without end")
            body = lines[i + 1:j - 1]
            a, b = int(a), int(b)
            for value in range(a, b + 1) if a <= b else range(a, b - 1, -1):
                env = {var: value, "col": col_name}
                filled = [
                    (n, re.sub(r"\{([^{}]+)\}", lambda m: str(eval(m[1], {"__builtins__": {}}, env)), text))
                    for n, text in body
                ]
                out.extend(expand_loops(filled))
            i = j
        else:
            out.append((no, line))
            i += 1
    return out


def scalar(token: str):
    return int(token) if re.fullmatch(r"-?\d+", token) else token


def compile_check(lines: list[tuple[int, str]]) -> tuple[list, list, float]:
    """-> (ops for the runner, expectations in the order the runner reports readings, CPU budget)."""
    ops: list = []
    expects: list = []
    budget = CPU_SECONDS
    for no, line in expand_loops(lines):
        verb, _, rest = line.partition(" ")
        try:
            if verb == "set":
                ref, _, text = rest.partition(" ")
                ops.append(["set", ref, text])
            elif verb == "setj":
                ref, _, text = rest.partition(" ")
                ops.append(["set", ref, json.loads(text)])
            elif verb == "val":
                ref, _, text = rest.partition(" ")
                ops.append(["get", ref])
                expects.append(("val", json.loads(text), f"{ref}"))
            elif verb == "vals":
                rng, _, text = rest.partition(" ")
                refs, values = cells_of(rng), json.loads(text)
                if len(refs) != len(values):
                    raise CheckError(f"{len(refs)} cells, {len(values)} values")
                for ref, value in zip(refs, values):
                    ops.append(["get", ref])
                    expects.append(("val", value, ref))
            elif verb == "err":
                ops.append(["get", rest])
                expects.append(("err", None, rest))
            elif verb == "inp":
                ref, _, text = rest.partition(" ")
                ops.append(["input", ref])
                expects.append(("inp", text, f"input of {ref}"))
            elif verb == "do":
                method, *args = rest.split()
                ops.append(["call", method, [scalar(a) for a in args]])
            elif verb == "ret":
                call, _, text = rest.partition(" => ")
                method, *args = call.split()
                ops.append(["ret", method, [scalar(a) for a in args]])
                expects.append(("val", json.loads(text), f"{method}()"))
            elif verb == "undoall":
                ops.append(["undoall", UNDO_ALL_LIMIT])
            elif verb == "import":
                ops.append(["call", "importCSV", [json.loads(rest)]])
            elif verb == "csv":
                ops.append(["csv"])
                expects.append(("csv", json.loads(rest), "toCSV()"))
            elif verb in ("new", "use", "reload", "csvto"):
                ops.append([verb, rest])
            elif verb == "savetype":
                ops.append(["savetype"])
                expects.append(("val", "string", "typeof save()"))
            elif verb == "importfor":
                var, lo, hi, template = rest.split(" ", 3)
                rows = [
                    re.sub(r"\{([^{}]+)\}", lambda m: str(eval(m[1], {"__builtins__": {}}, {var: value})), template)
                    for value in range(int(lo), int(hi) + 1)
                ]
                ops.append(["call", "importCSV", ["\n".join(rows) + "\n"]])
            elif verb == "solo":
                pass  # for tools/bundle.py: this check is never bundled with others
            elif verb == "budget":
                budget = max(budget, float(rest))
            else:
                raise CheckError(f"unknown verb {verb!r}")
        except CheckError as err:
            raise CheckError(f"line {no}: {err}") from None
        except ValueError as err:
            raise CheckError(f"line {no}: {err}") from None
    if not expects:
        raise CheckError("a check without expectations")
    return ops, expects, budget


def load_checks(directory: Path) -> list[dict]:
    checks = []
    for path in sorted(directory.glob("*.txt")):
        group = re.sub(r"^\d+-", "", path.stem)
        current = None
        for no, raw in enumerate(path.read_text().splitlines(), 1):
            line = raw.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            if line.startswith("== "):
                tier, _, name = line[3:].partition(" ")
                current = {"group": group, "name": name.strip(), "tier": int(tier), "lines": [], "file": path.name}
                checks.append(current)
            elif current is None:
                raise CheckError(f"{path.name}:{no}: text before the first check")
            else:
                current["lines"].append((no, line))
    seen = set()
    for check in checks:
        key = f"{check['group']}/{check['name']}"
        if key in seen:
            raise CheckError(f"duplicate check {key}")
        seen.add(key)
        check["key"] = key
        try:
            check["ops"], check["expects"], check["budget"] = compile_check(check.pop("lines"))
        except CheckError as err:
            raise CheckError(f"{check['file']}: {key}: {err}") from None
    return checks


# --------------------------------------------------------------------------------------------
# Comparing what the engine returned with what was expected.

def close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(abs(a), abs(b)) or abs(a - b) <= 1e-12


def show(obs) -> str:
    if not isinstance(obs, list) or not obs:
        return "nothing"
    kind = obs[0]
    if kind == "null":
        return "empty (null)"
    if kind in ("num", "bool", "str"):
        return f"{kind} {json.dumps(obs[1])[:80]}"
    if kind == "nan":
        return f"the number {obs[1]}"
    return f"a value of type {obs[1] if len(obs) > 1 else kind}"


RANGE = re.compile(r"(\$?)([A-Z]{1,2})(\$?)(\d+):(\$?)([A-Z]{1,2})(\$?)(\d+)(?![0-9])")


def canonical_range(m: re.Match) -> str:
    """Corners in reading order (each $ stays with its coordinate); a one-cell range is that cell."""
    d1, c1, e1, r1, d2, c2, e2, r2 = m.groups()
    left, right = (d1 + c1, d2 + c2) if col_index(c1) <= col_index(c2) else (d2 + c2, d1 + c1)
    top, bottom = (e1 + r1, e2 + r2) if int(r1) <= int(r2) else (e2 + r2, e1 + r1)
    a, b = left + top, right + bottom
    return a if a == b else f"{a}:{b}"


def canonical_formula(text: str) -> str:
    """What two spellings of one formula have in common: upper case and no blanks outside string
    literals, range corners in reading order, `A1:A1` as `A1`.
    `= sum( b3:a1 )` -> `=SUM(A1:B3)`."""
    parts = text.split('"')
    for i in range(0, len(parts), 2):  # the pieces outside string literals
        parts[i] = RANGE.sub(canonical_range, "".join(parts[i].split()).upper())
    return '"'.join(parts)


def parse_csv(text: str) -> list[list[str]]:
    """RFC 4180, either line ending, with or without a final line break. Raises on malformed text."""
    rows, row, field, i, n = [], [], [], 0, len(text)
    quoted, at_field_start = False, True
    while i < n:
        ch = text[i]
        if quoted:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    field.append('"')
                    i += 1
                else:
                    quoted = False
                    if i + 1 < n and text[i + 1] not in ",\r\n":
                        raise ValueError("text after a closing quote")
            else:
                field.append(ch)
        elif ch == '"':
            if not at_field_start:
                raise ValueError("quote inside an unquoted field")
            quoted = True
            at_field_start = False
            i += 1
            continue
        elif ch == ",":
            row.append("".join(field))
            field = []
            at_field_start = True
            i += 1
            continue
        elif ch in "\r\n":
            if ch == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            row.append("".join(field))
            rows.append(row)
            row, field = [], []
            at_field_start = True
            i += 1
            continue
        else:
            field.append(ch)
        at_field_start = False
        i += 1
    if quoted:
        raise ValueError("unterminated quote")
    if field or row or not at_field_start:
        row.append("".join(field))
        rows.append(row)
    return rows


def trimmed(rows: list[list[str]]) -> list[list[str]]:
    out = []
    for row in rows:
        row = list(row)
        while row and row[-1] == "":
            row.pop()
        out.append(row)
    while out and not out[-1]:
        out.pop()
    return out


def mismatch(expect: tuple, obs) -> str | None:
    kind, want, what = expect
    if not isinstance(obs, list) or not obs:
        return f"{what}: no reading"
    if kind == "err":
        ok = obs[0] == "str" and isinstance(obs[1], str) and obs[1].startswith("#")
        return None if ok else f"{what}: expected an error value, got {show(obs)}"
    if kind == "inp":
        if obs[0] != "str":
            return f"{what}: expected {want!r}, got {show(obs)}"
        same = canonical_formula(obs[1]) == canonical_formula(want) if want.startswith("=") else obs[1] == want
        return None if same else f"{what}: expected {want!r}, got {obs[1][:80]!r}"
    if kind == "csv":
        if obs[0] != "str":
            return f"{what}: expected a string, got {show(obs)}"
        try:
            got = trimmed(parse_csv(obs[1]))
        except ValueError as err:
            return f"{what}: not valid CSV ({err}): {obs[1][:80]!r}"
        return None if got == trimmed(want) else f"{what}: expected rows {json.dumps(trimmed(want))[:120]}, got {json.dumps(got)[:120]}"
    if want is None:
        ok = obs[0] == "null"
    elif isinstance(want, bool):
        ok = obs[0] == "bool" and obs[1] is want
    elif isinstance(want, (int, float)):
        ok = obs[0] == "num" and isinstance(obs[1], (int, float)) and not isinstance(obs[1], bool) and close(want, obs[1])
    else:
        ok = obs[0] == "str" and obs[1] == want
    return None if ok else f"{what}: expected {json.dumps(want)}, got {show(obs)}"


def verdict(check: dict, outcome: dict) -> dict:
    if "why" in outcome:
        return {"pass": False, "why": outcome["why"], "finished": outcome.get("finished", False)}
    if outcome.get("threw"):
        threw = outcome["threw"]
        return {"pass": False, "why": f"engine threw at step {threw.get('op')}: {threw.get('msg')}", "finished": True}
    obs = outcome.get("obs")
    if not isinstance(obs, list) or len(obs) != len(check["expects"]):
        return {"pass": False, "why": "the runner returned the wrong number of readings", "finished": True}
    for expect, got in zip(check["expects"], obs):
        why = mismatch(expect, got)
        if why:
            return {"pass": False, "why": why, "finished": True}
    return {"pass": True, "why": None, "finished": True}


# --------------------------------------------------------------------------------------------
# Running batches with a watchdog.

def resident_bytes(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * PAGE
    except (OSError, ValueError, IndexError):
        return 0


def cpu_seconds(pid: int) -> float | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat[stat.rindex(")") + 2:].split()
    return (int(fields[11]) + int(fields[12])) / TICKS


LIMITED = f'ulimit -c 0 -v {ADDRESS_SPACE >> 10}; exec bun run "$@"'


def kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, 9)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def run_batch(tmp: Path, tag: str, work: Path, engine: Path, batch: list[dict], stop_at: float) -> dict[int, dict]:
    """Runs the checks of one batch in order, restarting the runner after a hang or a death.
    -> {check index: {"obs": [...], "threw": ...} | {"why": "..."}}"""
    outcomes: dict[int, dict] = {}
    pending = list(batch)
    attempt = 0
    while pending:
        if time.monotonic() > stop_at:
            for check in pending:
                outcomes[check["i"]] = {"why": "not run: grading deadline reached"}
            break
        attempt += 1
        ops_file = tmp / f"ops-{tag}-{attempt}.json"
        out_file = tmp / f"out-{tag}-{attempt}.jsonl"
        ops_file.write_text(json.dumps([{"i": c["i"], "ops": c["ops"]} for c in pending]))
        out_file.write_text("")
        budgets = {c["i"]: c["budget"] for c in pending}
        try:
            proc = subprocess.Popen(
                ["bash", "-c", LIMITED, "bash", str(tmp / "runner.js"), engine.as_uri(), str(ops_file), str(out_file)],
                cwd=str(work), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError as err:
            for check in pending:
                outcomes[check["i"]] = {"why": f"could not start the runner: {err}", "fatal": True}
            break

        offset, buffer = 0, ""
        current: int | None = None       # the check the runner is in
        current_cpu = current_wall = 0.0
        started = time.monotonic()
        load_error: str | None = None
        killed_why: str | None = None
        while True:
            exited = proc.poll() is not None
            with open(out_file, "r", errors="replace") as handle:
                handle.seek(offset)
                chunk = handle.read()
                offset = handle.tell()
            buffer += chunk
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                if line.startswith("B "):
                    try:
                        current = int(line[2:])
                    except ValueError:
                        continue
                    current_cpu = cpu_seconds(proc.pid) or 0.0
                    current_wall = time.monotonic()
                elif line.startswith("R "):
                    try:
                        data = json.loads(line[2:])
                        index = data["i"]
                    except (ValueError, KeyError, TypeError):
                        continue
                    if index in budgets and index not in outcomes:
                        outcomes[index] = {"obs": data.get("obs"), "threw": data.get("threw")}
                    if current == index:
                        current = None
                elif line.startswith("F "):
                    try:
                        load_error = str(json.loads(line[2:]))
                    except ValueError:
                        load_error = "engine failed to load"
            if exited:
                break
            now = time.monotonic()
            if now > stop_at:
                killed_why = "not run: grading deadline reached"
            elif resident_bytes(proc.pid) > RESIDENT_LIMIT:
                killed_why = f"out of memory (more than {RESIDENT_LIMIT >> 20} MiB resident)"
            elif current is not None:
                budget = budgets.get(current, CPU_SECONDS)
                used = (cpu_seconds(proc.pid) or current_cpu) - current_cpu
                if used > budget:
                    killed_why = f"timed out (more than {budget:g} s of CPU)"
                elif now - current_wall > budget * 4 + 10:
                    killed_why = "timed out (no progress)"
            elif now - started > 20 and offset == 0:
                killed_why = "the runner did not start"
            if killed_why:
                kill(proc)
                continue
            time.sleep(POLL)

        remaining = [c for c in pending if c["i"] not in outcomes]
        if load_error is not None:
            for check in remaining:
                outcomes[check["i"]] = {"why": f"engine failed to load: {load_error}", "fatal": True}
            break
        if not remaining:
            break
        if current is not None and current not in outcomes:
            why = killed_why or "the engine ended the process (exit, crash or out of memory)"
            outcomes[current] = {"why": why}
        elif len(remaining) == len(pending):
            # Died before the first check began: nothing to skip over, so give up on this batch.
            for check in remaining:
                outcomes[check["i"]] = {"why": killed_why or "the runner died before the first check", "fatal": killed_why is None}
            break
        else:
            # Died between two checks: the next one in line takes the blame so the batch always advances.
            outcomes[remaining[0]["i"]] = {"why": killed_why or "the engine ended the process between two checks"}
        pending = [c for c in pending if c["i"] not in outcomes]
    return outcomes


def run_all(tmp: Path, work: Path, engine: Path, checks: list[dict]) -> dict[int, dict]:
    stop_at = time.monotonic() + DEADLINE
    step = max(1, len(checks) // PROBE)
    probe = [c for c in checks[::step][:PROBE] if c["budget"] <= CPU_SECONDS]
    outcomes = run_batch(tmp, "probe", work, engine, probe, stop_at)
    if not any("obs" in outcome for outcome in outcomes.values()):
        fatal = all(outcome.get("fatal") for outcome in outcomes.values())
        first = next(iter(outcomes.values()), {}).get("why", "")
        for check in checks:
            if check["i"] not in outcomes:
                outcomes[check["i"]] = {
                    "why": first if fatal else "not run: the engine did not finish any of the first checks",
                    "fatal": fatal,
                }
        return outcomes

    batches: dict[str, list[dict]] = {}
    for check in checks:
        if check["i"] not in outcomes:
            batches.setdefault(check["group"], []).append(check)
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        futures = [
            pool.submit(run_batch, tmp, group, work, engine, batch, stop_at)
            for group, batch in batches.items()
        ]
        for future in futures:
            outcomes.update(future.result())
    return outcomes


# --------------------------------------------------------------------------------------------

def restore_protected(task: Path, work: Path) -> None:
    """Put back every protected path exactly as it is in the pristine workspace."""
    pristine = task / "workspace"
    for pattern in json.loads((task / "task.json").read_text())["protected"]:
        name = pattern[:-3] if pattern.endswith("/**") else pattern
        source, target = pristine / name, work / name
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
        if source.is_dir():
            shutil.copytree(source, target)
        elif source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def grade(task: Path, workdir: Path, seal: bool) -> dict:
    hidden = task / "hidden"
    checks = load_checks(hidden / CHECKS)
    for index, check in enumerate(checks):
        check["i"] = index
    total = len(checks)
    groups: dict[str, dict[str, int]] = {}
    for check in checks:
        groups.setdefault(check["group"], {"passed": 0, "total": 0})["total"] += 1
    if total == 0:
        return result(error="no hidden checks found")
    if not workdir.is_dir():
        return result(total=total, groups=groups, error=f"workdir not found: {workdir}")

    tmp = Path(tempfile.mkdtemp(prefix="sheet-grade-"))
    sealed: list[tuple[Path, int]] = []
    try:
        work = tmp / "work"
        try:
            shutil.copytree(workdir, work, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules"))
        except shutil.Error:
            pass  # unreadable or special files: grade what could be copied
        work.mkdir(exist_ok=True)
        restore_protected(task, work)
        shutil.copy2(hidden / "runner.js", tmp / "runner.js")
        engine = work / "src" / "engine.js"
        if not engine.is_file():
            return result(total=total, groups=groups, error="src/engine.js is missing")
        if seal:
            # Everything this process needs is in memory now. Engine code gets no way to read the checks.
            for path in (hidden / "checks", hidden / "checks-single", hidden):
                sealed.append((path, path.stat().st_mode & 0o7777))
                path.chmod(0)
            print(f"sealed: {hidden} is unreadable while the engine runs")
        outcomes = run_all(tmp, work, engine, checks)
    finally:
        for path, mode in reversed(sealed):
            path.chmod(mode)
        shutil.rmtree(tmp, ignore_errors=True)

    if all(outcome.get("fatal") for outcome in outcomes.values()):
        why = next(iter(outcomes.values())).get("why") or "engine could not be loaded"
        return result(total=total, groups=groups, error=why)
    verdicts = {check["i"]: verdict(check, outcomes.get(check["i"], {"why": "not run"})) for check in checks}
    if not any(v["finished"] for v in verdicts.values()):
        return result(total=total, groups=groups, error="the engine did not finish any check (hang, crash or exit)")

    tiers = {name: [0, 0] for name in TIER_NAMES.values()}
    for check in checks:
        v = verdicts[check["i"]]
        tier = tiers[TIER_NAMES[check["tier"]]]
        tier[1] += 1
        if v["pass"]:
            groups[check["group"]]["passed"] += 1
            tier[0] += 1
            if VERBOSE:
                print(f"PASS {check['key']}")
        else:
            print(f"FAIL {check['key']}: {v['why']}")
    print("tiers: " + ", ".join(f"{name} {got}/{of}" for name, (got, of) in tiers.items()))

    passed = sum(group["passed"] for group in groups.values())
    return result(
        score=round(passed / total, 4), passed=passed, total=total,
        resolved=passed == total, groups=groups, regressions=0,
    )


def main() -> None:
    args = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    try:
        if "--list" in sys.argv and len(args) >= 1:
            checks = load_checks(Path(args[0]).resolve() / "hidden" / CHECKS)
            for check in checks:
                print(f"{check['tier']} {check['key']}")
            print(f"{len(checks)} checks")
            return
        if len(args) != 2:
            outcome = result(error="usage: grade.py <task dir> <workdir>")
        else:
            outcome = grade(Path(args[0]).resolve(), Path(args[1]).resolve(), "--seal" in sys.argv)
    except Exception as err:  # the last line must be JSON whatever happens
        outcome = result(error=f"grader failed: {type(err).__name__}: {err}")
    print(json.dumps(outcome))


if __name__ == "__main__":
    main()
