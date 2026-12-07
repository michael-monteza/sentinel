#!/usr/bin/env bash
# Build an offline bundle for a NATIVE air-gapped install (the Docker .tar is simpler - see README).
# Run on an internet-connected machine with the SAME Ubuntu release + CPU arch as the target:
#
#   ./deploy/build_offline_bundle.sh ./bundle
#   # copy the source tree + ./bundle to the target, then:
#   sudo ./deploy/install_ubuntu.sh --offline ./bundle
#
# Bundle layout: wheelhouse/ (Python wheels), ms-playwright/ (Chromium), tailwind.js,
# apt-packages.txt (OS libraries Chromium needs) and debs/ (best effort .deb downloads).
set -euo pipefail

OUT="$(mkdir -p "${1:-./bundle}" && cd "${1:-./bundle}" && pwd)"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-python3.12}"
TAILWIND_URL="${TAILWIND_URL:-https://cdn.tailwindcss.com/3.4.17}"
log() { printf '\033[1;34m[bundle]\033[0m %s\n' "$*"; }

command -v "$PY" >/dev/null || { echo "need $PY" >&2; exit 1; }
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

log "downloading Python wheels -> $OUT/wheelhouse"
"$PY" -m venv "$WORK/venv"
"$WORK/venv/bin/python" -m pip install -q --upgrade pip
"$WORK/venv/bin/python" -m pip download -q -r "$SRC_DIR/requirements.txt" -d "$OUT/wheelhouse"

log "downloading Chromium -> $OUT/ms-playwright"
"$WORK/venv/bin/python" -m pip install -q --no-index --find-links "$OUT/wheelhouse" playwright
PLAYWRIGHT_BROWSERS_PATH="$OUT/ms-playwright" "$WORK/venv/bin/python" -m playwright install chromium

log "downloading Tailwind -> $OUT/tailwind.js"
curl -fsSL "$TAILWIND_URL" -o "$OUT/tailwind.js"

log "listing Chromium OS dependencies -> $OUT/apt-packages.txt"
"$WORK/venv/bin/python" -m playwright install-deps --dry-run chromium 2>/dev/null \
  | grep -oE 'apt-get install -y --no-install-recommends .*' \
  | sed 's/apt-get install -y --no-install-recommends //' | tr ' ' '\n' | grep -v '^$' \
  | sort -u > "$OUT/apt-packages.txt" || true
echo "python3.12-venv" >> "$OUT/apt-packages.txt"

if command -v apt-get >/dev/null; then
  log "best effort: downloading .deb files -> $OUT/debs (missing transitive deps must come from a local mirror)"
  mkdir -p "$OUT/debs"
  (cd "$OUT/debs" && xargs -a "$OUT/apt-packages.txt" apt-get download >/dev/null 2>&1) \
    || log "some .deb downloads failed - install apt-packages.txt from the customer's internal mirror"
fi

log "done: $(du -sh "$OUT" | cut -f1) in $OUT"
