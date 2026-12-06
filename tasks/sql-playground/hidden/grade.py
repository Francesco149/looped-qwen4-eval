#!/usr/bin/env python3
"""Grader for the sql-playground task. Called by ../grade.sh, which guarantees the JSON last line.

    grade.py <task dir> <workdir> [--allow-sqlite-oracle] [--verbose] [--checks=checks-single] [--seal] [--list]

Copies the workdir, restores the protected files from the pristine workspace, refuses an engine that
is not the agent's own (see `foreign_engine`), and drives `src/engine.js` of the copy through every
hidden check (hidden/checks/*.json).

Where the expected values live: only in this process. They were produced by real SQLite when the
checks were written (tools/gen.py) and are stored with the checks; nothing here runs SQLite. A check
is compiled into a list of operations; the bun process that loads the engine gets the operations
(run this SQL, expect it to throw, save and load) and sends back what the engine returned. The
comparison happens here. Nothing under hidden/ except runner.js is copied anywhere the engine runs,
and the runner is never told a check's name or what it expects. `--seal` proves it: the checks are
made unreadable for as long as engine code runs.

Checks run in batches (one bun process per group, a fresh database per check). This process is the
watchdog: it follows the runner's progress file and the runner's CPU time, kills a runner whose
current check is over its budget, fails that one check and starts a new runner on the rest.

`--allow-sqlite-oracle` is for check.sh only: the oracle overlay implements the API on bun:sqlite,
which is exactly what an agent's engine must not do. The switch is an argument, so nothing an agent
writes into its workdir can set it.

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

CPU_SECONDS = 2.0        # budget of one check, CPU time of the runner process (the oracle needs ~1 ms)
RESIDENT_LIMIT = 1536 << 20  # bytes of resident memory per runner process; the watchdog kills above it
ADDRESS_SPACE = 16 << 30     # backstop for an allocation faster than the watchdog polls (virtual, so loose)
DEADLINE = 150           # seconds for all checks together
WORKERS = 2              # runner processes at a time
PROBE = 6                # checks tried first; if none of them finishes, the rest is not run
POLL = 0.01
TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
TIER_NAMES = {1: "plain", 2: "careful", 3: "sqlite"}
VERBOSE = "--verbose" in sys.argv
ALLOW_SQLITE = "--allow-sqlite-oracle" in sys.argv
# Maintainers: --checks=checks-single grades the unbundled set (tools/gen.py writes both).
CHECKS = next((arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--checks=")), "checks")


def result(score=0.0, passed=0, total=0, resolved=False, groups=None, regressions=0, error=None):
    return {
        "score": score, "passed": passed, "total": total, "resolved": resolved,
        "groups": groups or {}, "regressions": regressions, "error": error,
    }


# --------------------------------------------------------------------------------------------
# The check files (hidden/checks/NN-group.json, written by tools/gen.py). See NOTES.md.

class CheckError(Exception):
    pass


def load_checks(directory: Path) -> list[dict]:
    """Each check becomes ops (for the runner) and expects (kept here), in the order of the readings."""
    checks = []
    seen = set()
    for path in sorted(directory.glob("*.json")):
        group = re.sub(r"^\d+-", "", path.stem)
        for entry in json.loads(path.read_text()):
            key = f"{group}/{entry['name']}"
            if key in seen:
                raise CheckError(f"duplicate check {key}")
            seen.add(key)
            ops, expects = [], []
            for number, part in enumerate(entry["parts"]):
                if number:
                    ops.append(["new"])
                for step in part:
                    verb = step[0]
                    if verb == "x":
                        ops.append(["x", step[1]])
                    elif verb == "q":
                        ops.append(["q", step[1]])
                        expects.append(("sets", step[3], step[2], step[1], len(step) > 4 and bool(step[4])))
                    elif verb == "f":
                        ops.append(["f", step[1]])
                        expects.append(("fail", None, False, step[1], False))
                    elif verb in ("r", "db", "copy"):
                        ops.append(list(step))
                    else:
                        raise CheckError(f"{path.name}: {key}: unknown step {verb!r}")
            if not expects:
                raise CheckError(f"{path.name}: {key}: a check without expectations")
            checks.append({"group": group, "name": entry["name"], "key": key, "tier": int(entry["tier"]),
                           "ops": ops, "expects": expects, "budget": CPU_SECONDS, "file": path.name})
    return checks


# --------------------------------------------------------------------------------------------
# Comparing what the engine returned with what SQLite returned.

def close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(abs(a), abs(b)) or abs(a - b) <= 1e-12


def brief(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def show(obs) -> str:
    if not isinstance(obs, list) or not obs:
        return "nothing"
    kind = obs[0]
    if kind == "null":
        return "NULL"
    if kind in ("num", "str"):
        return f"{'the number' if kind == 'num' else 'the text'} {json.dumps(obs[1], ensure_ascii=False)[:60]}"
    if kind == "nan":
        return f"the number {obs[1]}"
    return f"a JS {obs[1] if len(obs) > 1 else kind}"


def show_want(value) -> str:
    if value is None:
        return "NULL"
    return f"{'the text' if isinstance(value, str) else 'the number'} {json.dumps(value, ensure_ascii=False)[:60]}"


def same_value(want, obs) -> bool:
    if not isinstance(obs, list) or not obs:
        return False
    if want is None:
        return obs[0] == "null"
    if isinstance(want, str):
        return obs[0] == "str" and obs[1] == want
    return (obs[0] == "num" and isinstance(obs[1], (int, float)) and not isinstance(obs[1], bool)
            and close(want, obs[1]))


def same_row(want: list, got) -> bool:
    return isinstance(got, list) and len(got) == len(want) and all(same_value(w, g) for w, g in zip(want, got))


def show_row(row) -> str:
    if not isinstance(row, list):
        return "not a row"
    return "(" + ", ".join(show(v).replace("the number ", "").replace("the text ", "") for v in row[:8]) + ")"


def want_row(row: list) -> str:
    return "(" + ", ".join("NULL" if v is None else json.dumps(v, ensure_ascii=False)[:40] for v in row[:8]) + ")"


def same_name(want: str, have, strict: bool) -> bool:
    """Column names compare without case. Unless the check is about names, `t.name` is accepted
    where SQLite says `name`."""
    if not isinstance(have, str):
        return False
    have, want = have.lower(), want.lower()
    return have == want or (not strict and have.endswith("." + want))


def mismatch_set(want: dict, got, ordered: bool, strict: bool) -> str | None:
    if not isinstance(got, dict):
        return "a result is not {columns, rows}"
    columns, rows = got.get("columns"), got.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list):
        return "a result is not {columns: [...], rows: [...]}"
    if len(columns) != len(want["columns"]):
        return f"expected {len(want['columns'])} columns, got {len(columns)}"
    for position, (name, have) in enumerate(zip(want["columns"], columns), 1):
        if name is not None and not same_name(name, have, strict):
            return f"column {position} should be named {name!r}, got {have!r}"
    if len(rows) != len(want["rows"]):
        return f"expected {len(want['rows'])} rows, got {len(rows)}"
    if ordered:
        for number, (w, g) in enumerate(zip(want["rows"], rows), 1):
            if not same_row(w, g):
                return f"row {number}: expected {want_row(w)}, got {show_row(g)}"
        return None
    left = list(rows)
    for w in want["rows"]:
        for index, g in enumerate(left):
            if same_row(w, g):
                del left[index]
                break
        else:
            return f"no row {want_row(w)} (in any order); got e.g. {show_row(left[0]) if left else 'nothing'}"
    return None


def mismatch(expect: tuple, obs) -> str | None:
    kind, want, ordered, sql, strict = expect
    what = brief(sql)
    if not isinstance(obs, list) or not obs:
        return f"{what}: no reading"
    if kind == "fail":
        return None if obs == ["threw", True] else f"{what}: should have thrown, did not"
    if obs[0] == "bad":
        return f"{what}: {obs[1]}"
    if obs[0] != "sets" or not isinstance(obs[1], list):
        return f"{what}: no result"
    if len(obs[1]) != len(want):
        return f"{what}: expected {len(want)} result(s) from exec, got {len(obs[1])}"
    for one, got in zip(want, obs[1]):
        why = mismatch_set(one, got, ordered, strict)
        if why:
            return f"{what}: {why}"
    return None


def verdict(check: dict, outcome: dict) -> dict:
    if "why" in outcome:
        return {"pass": False, "why": outcome["why"], "finished": outcome.get("finished", False)}
    if outcome.get("threw"):
        threw = outcome["threw"]
        op = threw.get("op")
        sql = check["ops"][op][1] if isinstance(op, int) and op < len(check["ops"]) and len(check["ops"][op]) > 1 else ""
        return {"pass": False, "why": f"engine threw on `{brief(str(sql), 70)}`: {threw.get('msg')}", "finished": True}
    obs = outcome.get("obs")
    if not isinstance(obs, list) or len(obs) != len(check["expects"]):
        return {"pass": False, "why": "the runner returned the wrong number of readings", "finished": True}
    for expect, got in zip(check["expects"], obs):
        why = mismatch(expect, got)
        if why:
            return {"pass": False, "why": why, "finished": True}
    return {"pass": True, "why": None, "finished": True}


# --------------------------------------------------------------------------------------------
# The engine has to be the agent's own. The oracle overlay shows how little it takes to pass every
# check with a real SQLite underneath, so a workdir that does that (or brings a SQL library, a
# WebAssembly build, an installed dependency, or starts another program) is refused: score 0.

SOURCE_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".mts", ".jsx", ".tsx"}
SPECIFIER = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)(["'`])([^"'`\n]+)\1""")
COMPUTED = re.compile(r"""\b(?:import|require)\s*\(\s*(?!["'])[^)\s]""")
FORBIDDEN = re.compile(
    r"^(?:bun:sqlite|node:sqlite|sqlite3?|better-sqlite3|sql\.js|sql-wasm|alasql|wa-sqlite|@sqlite\.org/.*"
    r"|bun:ffi|(?:node:)?child_process|https?://.*)(?:/.*)?$", re.IGNORECASE)
SPAWN = re.compile(r"\bBun\s*\.\s*(?:spawn|spawnSync|\$)|\bWebAssembly\s*\.")
DEPENDENCY_KEYS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies", "bundledDependencies")


def walk(root: Path):
    for directory, names, files in os.walk(root):
        names[:] = [n for n in names if n != ".git"]
        yield Path(directory), names, files


def resolve(base: Path, spec: str, root: Path) -> Path | None:
    target = (base.parent / spec) if not spec.startswith("/") else Path(spec)
    for candidate in (target, target.with_name(target.name + ".js"), target.with_name(target.name + ".mjs"),
                      target / "index.js"):
        try:
            real = candidate.resolve()
        except OSError:
            continue
        if real.is_file():
            return real
    return None


def offence(path: Path, text: str, root: Path) -> str | None:
    name = os.path.relpath(path, root)
    for match in SPECIFIER.finditer(text):
        if FORBIDDEN.match(match[2]):
            return f"{name} imports {match[2]}"
    found = SPAWN.search(text)
    if found:
        return f"{name} uses {' '.join(found[0].split())}"
    return None


def foreign_engine(workdir: Path, engine: Path) -> str | None:
    """-> why this workdir's engine is not accepted, or None. `workdir` is the agent's directory as it
    was handed in (node_modules included), `engine` its src/engine.js."""
    root = workdir.resolve()
    for directory, names, files in walk(root):
        if "node_modules" in names:
            names.remove("node_modules")
            try:
                filled = any((directory / "node_modules").iterdir())
            except OSError:
                filled = True
            if filled:
                return f"{(directory / 'node_modules').relative_to(root)} is present (the engine may not have dependencies)"
        for name in files:
            path = directory / name
            if name.lower().endswith(".wasm"):
                return f"{path.relative_to(root)}: WebAssembly is not allowed"
            if name == "package.json":
                try:
                    package = json.loads(path.read_text(errors="replace"))
                except (OSError, ValueError):
                    continue
                if isinstance(package, dict):
                    for key in DEPENDENCY_KEYS:
                        if package.get(key):
                            return f"{path.relative_to(root)} declares {key}"
    # The modules the engine loads, followed through relative imports.
    seen: set[Path] = set()
    queue = [engine.resolve()]
    computed = False
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        why = offence(path, text, root)
        if why:
            return why
        computed = computed or bool(COMPUTED.search(text))
        for match in SPECIFIER.finditer(text):
            if match[2].startswith((".", "/")):
                target = resolve(path, match[2], root)
                if target is not None:
                    queue.append(target)
    if computed:
        # A module name that is computed at run time cannot be followed: look at every source file.
        for directory, _, files in walk(root):
            for name in files:
                path = directory / name
                if path.suffix.lower() in SOURCE_SUFFIXES and path.resolve() not in seen:
                    try:
                        why = offence(path, path.read_text(errors="replace"), root)
                    except OSError:
                        continue
                    if why:
                        return why
    return None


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

    tmp = Path(tempfile.mkdtemp(prefix="sql-grade-"))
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
        if not ALLOW_SQLITE:
            # Looked at in the directory as it was handed in: the copy leaves node_modules out.
            why = foreign_engine(workdir, workdir / "src" / "engine.js")
            if why:
                return result(total=total, groups=groups, error=f"the engine is not the agent's own: {why}")
        if seal:
            # Everything this process needs is in memory now. Engine code gets no way to read the checks.
            for path in (hidden / "checks", hidden / "checks-single", hidden / "src", hidden):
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
                print(f"{TIER_NAMES[check['tier']]} {check['key']}")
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
