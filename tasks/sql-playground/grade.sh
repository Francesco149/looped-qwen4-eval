#!/usr/bin/env bash
# grade.sh <workdir>: grade a finished workdir. The last line of stdout is always one JSON object
# and the exit code is always 0 (see ../../CONTRACT.md). The work is done by hidden/grade.py.
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
workdir="${1:-}"

fallback() {
  printf '{"score": 0.0, "passed": 0, "total": 0, "resolved": false, "groups": {}, "regressions": 0, "error": "%s"}\n' "$1"
  exit 0
}

[ -n "$workdir" ] || fallback "usage: grade.sh <workdir>"
command -v python3 >/dev/null 2>&1 || fallback "python3 not found"
command -v bun >/dev/null 2>&1 || fallback "bun not found"

# Memory: every runner process has an address-space limit (hidden/grade.py). Where a systemd user
# manager is available the whole grade also runs in a scope with a hard cap, like utils/cap-run.sh.
cap=()
if command -v systemd-run >/dev/null 2>&1 \
  && systemd-run --user --quiet --scope -p MemoryMax=6G -p MemorySwapMax=0 -- true >/dev/null 2>&1; then
  cap=(systemd-run --user --quiet --scope -p MemoryMax=6G -p MemorySwapMax=0 --)
fi

out="$(timeout -k 5 170 "${cap[@]}" python3 -I "$here/hidden/grade.py" "$here" "$workdir" "${@:2}" 2>/dev/null)"
rc=$?
last="$(printf '%s\n' "$out" | tail -n 1)"
if [ "$rc" -ne 0 ] || ! printf '%s' "$last" | python3 -I -c 'import json,sys; d=json.loads(sys.stdin.read()); assert "score" in d' 2>/dev/null; then
  printf '%s\n' "$out" | head -n 50
  fallback "grader did not finish (exit $rc)"
fi
printf '%s\n' "$out"
exit 0
