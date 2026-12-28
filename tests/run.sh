#!/usr/bin/env bash
# Everything CI runs, in parallel. Usage: tests/run.sh
cd "$(dirname "$0")/.."
export UV_LINK_MODE=copy; unset VIRTUAL_ENV
uv sync -q
P=$(ls .venv/Scripts/python.exe .venv/bin/python 2>/dev/null | head -1)
T=$(mktemp -d)
job() { local name=$1; shift; { "$@" >"$T/$name" 2>&1; echo $? >"$T/$name.exit"; } & }
job lint "$P" -m ruff check
job format "$P" -m ruff format --check
for system in win32 linux darwin; do job "types-$system" "$P" -m mypy --platform $system --cache-dir ".mypy_cache/$system"; done
job unit "$P" -m pytest tests/unit
for v in latest old; do
  job "$v-kernel" "$P" -m pytest tests/integration/test_kernel.py -k "$v" -n 2
  for f in files_and_jobs streams sync results cli ssh watch; do job "$v-$f" "$P" -m pytest "tests/integration/test_$f.py" -k "$v"; done
done
case "$P" in *Scripts*) job console "$P" -m pytest tests/integration/test_console.py -k latest --timeout 60;; esac
job browser "$P" -m pytest tests/integration/test_browser.py -k latest --timeout 60
wait
bad=0
for e in "$T"/*.exit; do
  n=${e%.exit}
  if [ "$(cat "$e")" = 0 ]; then echo "ok    $(basename "$n")  $(tail -1 "$n")"; else bad=1; echo "FAIL  $(basename "$n")"; tail -40 "$n"; fi
done
exit $bad
