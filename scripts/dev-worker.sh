#!/usr/bin/env bash
# Create a venv for services/pc-worker, install it, run the worker (mock adapter by default).
# The worker is outbound-only: it dials BACKEND_URL and listens on nothing.
# Usage: scripts/dev-worker.sh [--adapter mock|claude_agent_sdk] [--skip-install]
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
svc="$root/services/pc-worker"
adapter="mock"
install=1
while [ $# -gt 0 ]; do
  case "$1" in
    --adapter) adapter="${2:?--adapter needs a value}"; shift 2 ;;
    --skip-install) install=0; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
case "$adapter" in mock|claude_agent_sdk) ;; *) echo "bad adapter: $adapter" >&2; exit 2 ;; esac

cd "$svc"
[ -d .venv ] || python3.12 -m venv .venv 2>/dev/null || python3 -m venv .venv
# shellcheck disable=SC1091
if [ -f .venv/bin/activate ]; then . .venv/bin/activate; else . .venv/Scripts/activate; fi

if [ "$install" -eq 1 ]; then
  python -m pip install --quiet --upgrade pip
  python -m pip install --quiet -e ".[dev]"
fi
if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "Created .env from .env.example. Set BACKEND_URL and WORKER_TOKEN (git-ignored)."
fi

export CLAUDE_ADAPTER="$adapter"
echo "Worker starting with CLAUDE_ADAPTER=$adapter (outbound-only)"
exec python -m worker.main
