#!/usr/bin/env bash
# Create a venv for services/backend, install it, run uvicorn on 8077.
# Usage: scripts/dev-backend.sh [--no-reload] [--skip-install]   (PORT=8077 to override)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
svc="$root/services/backend"
port="${PORT:-8077}"
reload="--reload"
install=1
for a in "$@"; do
  case "$a" in
    --no-reload) reload="" ;;
    --skip-install) install=0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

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
  echo "Created .env from .env.example (git-ignored). Review it."
fi

echo "Backend: http://localhost:$port  (docs: /docs, health: /health)"
# shellcheck disable=SC2086
exec python -m uvicorn app.main:app --port "$port" $reload
