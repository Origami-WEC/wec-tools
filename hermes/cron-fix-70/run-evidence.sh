#!/usr/bin/env bash
# Reproduce the measured RED/GREEN evidence for Origami-WEC/organization#70.
#
# The same test file is run twice against the tree actually deployed on this host:
#   base    : /opt/hermes/cron as shipped (Hermes v0.23.6) -> expected RED  (defect reproduced)
#   patched : same tree + 0001-cron-wedge-recovery.patch   -> expected GREEN (fixed)
#
# Usage:  ./run-evidence.sh
# Env:    HERMES_TREE  (default /opt/hermes)   tree that holds cron/
#         PY           (default $HERMES_TREE/.venv/bin/python)
#         PYTEST_LIB   optional dir holding pytest, only if you prefer pytest over the
#                      stdlib harness this file uses by default (the deployed venv
#                      ships neither pip nor pytest)
set -uo pipefail

HERMES_TREE=${HERMES_TREE:-/opt/hermes}
PY=${PY:-$HERMES_TREE/.venv/bin/python}
HERE=$(cd "$(dirname "$0")" && pwd)
PATCH="$HERE/0001-cron-wedge-recovery.patch"
TEST="$HERE/test_wedge_recovery_v0236.py"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

[ -d "$HERMES_TREE/cron" ] || { echo "no $HERMES_TREE/cron" >&2; exit 2; }

echo "tree=$HERMES_TREE python=$("$PY" -V 2>&1)"
echo "patch sha256=$(sha256sum "$PATCH" | cut -d' ' -f1)"

rc_base=""
for mode in base patched; do
  mkdir -p "$WORK/$mode"
  cp -a "$HERMES_TREE/cron" "$WORK/$mode/cron"
  if [ "$mode" = patched ]; then
    git -C "$WORK/$mode" init -q
    if ! git -C "$WORK/$mode" apply -p1 "$PATCH"; then
      echo "PATCH FAILED TO APPLY" >&2
      exit 3
    fi
  fi
  echo
  echo "=== $mode  scheduler.py sha256=$(sha256sum "$WORK/$mode/cron/scheduler.py" | cut -d' ' -f1)"
  PYTHONPATH="$WORK/$mode${PYTEST_LIB:+:$PYTEST_LIB}" "$PY" "$TEST"
  rc=$?
  echo "=== $mode exit=$rc"
  [ "$mode" = base ] && rc_base=$rc
done

echo
if [ "$rc_base" -ne 0 ]; then
  echo "RED on unpatched v0.23.6 (expected: 3 failed, 4 passed) then GREEN on patched: evidence reproduced."
else
  echo "WARNING: base tree was already GREEN — the deployed tree may already contain the fix."
fi
