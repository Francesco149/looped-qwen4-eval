#!/usr/bin/env bash
# The oracle gate (CONTRACT.md): the untouched fixture must score low and not resolve, and the
# fixture with the oracle overlaid must score exactly 1.0 and resolve. Exit 0 only if both hold.
#
# The oracle overlay implements the engine API on bun:sqlite. That is what an agent's engine must not
# do, so the grader refuses it unless it is told `--allow-sqlite-oracle`, which only this script
# passes: it is an argument to the grader, not something a workdir can contain. The gate also checks
# the refusal itself: the same overlay graded without the switch must score 0 with an error.
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

cp -r "$here/workspace" "$tmp/fixture"
cp -r "$here/workspace" "$tmp/oracle"
cp -r "$here/oracle/." "$tmp/oracle/"

fixture="$("$here/grade.sh" "$tmp/fixture" | tail -n 1)"
oracle="$("$here/grade.sh" "$tmp/oracle" --allow-sqlite-oracle | tail -n 1)"
refused="$("$here/grade.sh" "$tmp/oracle" | tail -n 1)"
echo "fixture: $fixture"
echo "oracle:  $oracle"
echo "refused: $refused"

python3 -I - "$fixture" "$oracle" "$refused" <<'PY'
import json, sys
fixture, oracle, refused = (json.loads(arg) for arg in sys.argv[1:4])
problems = []
# The fixture has no engine at all, so the grader reports that as its error; anything else is a fault.
if fixture["error"] not in (None, "src/engine.js is missing"):
    problems.append(f"fixture: grader error: {fixture['error']}")
if not fixture["score"] <= 0.35:
    problems.append(f"fixture scores {fixture['score']}, must be <= 0.35")
if fixture["resolved"]:
    problems.append("fixture is resolved")
if fixture["total"] != oracle["total"] or fixture["total"] == 0:
    problems.append(f"fixture counts {fixture['total']} checks, oracle {oracle['total']}")
if oracle["error"] is not None:
    problems.append(f"oracle: grader error: {oracle['error']}")
if oracle["score"] != 1.0 or oracle["passed"] != oracle["total"]:
    problems.append(f"oracle scores {oracle['score']} ({oracle['passed']}/{oracle['total']}), must be 1.0")
if not oracle["resolved"]:
    problems.append("oracle is not resolved")
if refused["score"] != 0 or refused["resolved"] or not str(refused["error"]).startswith("the engine is not the agent's own"):
    problems.append(f"an engine on bun:sqlite was not refused without the switch: {refused}")
for problem in problems:
    print("GATE FAILED:", problem)
if not problems:
    print(f"gate ok: fixture {fixture['passed']}/{fixture['total']}, oracle {oracle['passed']}/{oracle['total']}, "
          "the same engine without the switch is refused")
sys.exit(1 if problems else 0)
PY
