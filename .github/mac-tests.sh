#!/bin/bash
# Run by the owner's Mac mini for mac-test/* branches: AssistantKit host tests, then the iPhone
# journey (scripts/ui_smoke.py). Own simulator, Python and temp folder; all removed at the end.
set -uo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d); trap 'rm -rf "$T" var/ui' EXIT
swift test --package-path apps/apple/AssistantKit --scratch-path "$T/spm" > "$RESULTS_DIR/swift-test.txt" 2>&1; A=$?
grep -E "error:|Executed" "$RESULTS_DIR/swift-test.txt" | tail -20
# The Mac has no Python 3.12: fetch one with uv into the temp folder (nothing is installed on the Mac).
export UV_PYTHON_INSTALL_DIR="$T/python" UV_CACHE_DIR="$T/uv-cache" UV_PYTHON_PREFERENCE=only-managed
python3 -m venv "$T/boot" && "$T/boot/bin/pip" install -q uv && "$T/boot/bin/uv" venv -q --python 3.12 "$T/venv" \
  && . "$T/venv/bin/activate" && "$T/boot/bin/uv" pip install -q -e "services/backend[dev]" -e "services/pc-worker[dev]" || exit 1
python scripts/ui_smoke.py > "$RESULTS_DIR/journey.txt" 2>&1; J=$?
cp -R var/ui "$RESULTS_DIR/ui" 2>/dev/null
grep -E "error:|never saw|passed|failed|Error" "$RESULTS_DIR/journey.txt" | tail -20
echo "host tests exit $A, journey exit $J"
[ "$A" = 0 ] && [ "$J" = 0 ]
