#!/usr/bin/env bash
# Project Sentinel start script (Docker ENTRYPOINT and systemd ExecStart).
#   RUNNER_MODE=local|server -> FastAPI dashboard + orchestrator (uvicorn)
#   RUNNER_MODE=agent        -> outbound polling worker (python -m app.agent)
# Any arguments are executed instead (e.g. `docker run ... itsm-sentinel pytest tests/`).
set -euo pipefail

APP_DIR="${SENTINEL_APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$APP_DIR"

# Docker: volumes mounted over ./config or ./artifacts/templates start empty -> seed the
# defaults shipped in the image (never overwrites files the operator already has).
if [[ -n "${SENTINEL_DEFAULTS_DIR:-}" && -d "${SENTINEL_DEFAULTS_DIR}" ]]; then
  for sub in config artifacts/templates; do
    if [[ -d "${SENTINEL_DEFAULTS_DIR}/${sub}" ]]; then
      mkdir -p "${APP_DIR}/${sub}"
      cp -rn "${SENTINEL_DEFAULTS_DIR}/${sub}/." "${APP_DIR}/${sub}/" 2>/dev/null || true
    fi
  done
fi
mkdir -p artifacts/screenshots artifacts/reports artifacts/uploads artifacts/schema_snapshots

PYTHON="${SENTINEL_PYTHON:-python3}"
[[ -x "${APP_DIR}/.venv/bin/python" ]] && PYTHON="${APP_DIR}/.venv/bin/python"

if [[ $# -gt 0 ]]; then
  exec "$@"
fi

MODE="${RUNNER_MODE:-local}"
case "$MODE" in
  agent)
    echo "[sentinel] starting polling agent -> ${AGENT_SERVER_URL:-<AGENT_SERVER_URL not set>}"
    exec "$PYTHON" -m app.agent
    ;;
  local|server)
    echo "[sentinel] starting dashboard (RUNNER_MODE=${MODE}) on ${SERVER_HOST:-0.0.0.0}:${SERVER_PORT:-8000}"
    exec "$PYTHON" -m uvicorn app.main:app \
      --host "${SERVER_HOST:-0.0.0.0}" --port "${SERVER_PORT:-8000}" \
      --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
      --log-level "${LOG_LEVEL:-info}"
    ;;
  *)
    echo "[sentinel] RUNNER_MODE must be local, server or agent (got '${MODE}')" >&2
    exit 64
    ;;
esac
