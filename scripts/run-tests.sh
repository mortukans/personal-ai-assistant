#!/usr/bin/env bash
# Run ruff + pytest for services/backend and services/pc-worker (mirrors CI).
# Runs both packages even if the first fails; exits non-zero if any failed.
# Usage: scripts/run-tests.sh [--skip-install]
set -uo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
install=1
[ "${1:-}" = "--skip-install" ] && install=0

failed=()
for pkg in backend pc-worker; do
  echo "=== $pkg ==="
  (
    set -e
    cd "$root/services/$pkg"
    [ -d .venv ] || python3.12 -m venv .venv 2>/dev/null || python3 -m venv .venv
    # shellcheck disable=SC1091
    if [ -f .venv/bin/activate ]; then . .venv/bin/activate; else . .venv/Scripts/activate; fi
    [ "$install" -eq 1 ] && python -m pip install --quiet -e ".[dev]"
    rc=0
    python -m ruff check . || rc=1
    python -m pytest -q || rc=1
    exit $rc
  ) || failed+=("$pkg")
done

if [ "${#failed[@]}" -gt 0 ]; then
  echo "FAILED: ${failed[*]}" >&2
  exit 1
fi
echo "All checks passed."
