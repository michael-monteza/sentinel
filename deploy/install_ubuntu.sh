#!/usr/bin/env bash
# Project Sentinel - native install on a headless Ubuntu Server (22.04+/24.04, x86_64/arm64).
#
#   sudo ./deploy/install_ubuntu.sh                       # dashboard, RUNNER_MODE=local
#   sudo ./deploy/install_ubuntu.sh --mode server         # cloud server for remote agents
#   sudo ./deploy/install_ubuntu.sh --mode agent \
#        --server-url https://sentinel.example.com --agent-token <token>
#   sudo ./deploy/install_ubuntu.sh --offline ./bundle    # air-gapped (see README)
#
# Idempotent: re-running upgrades the code and keeps .env, config/ and artifacts/.
set -euo pipefail

MODE="local"; INSTALL_DIR="/opt/itsm-sentinel"; SERVICE_USER="sentinel"; PORT="8000"
SERVER_URL=""; AGENT_TOKEN_IN=""; OFFLINE_DIR=""; WITH_SERVICE=1
TAILWIND_URL="${TAILWIND_URL:-https://cdn.tailwindcss.com/3.4.17}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
log()   { printf '\033[1;34m[sentinel]\033[0m %s\n' "$*"; }
die()   { printf '\033[1;31m[sentinel] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)         MODE="${2:?}"; shift 2 ;;
    --dir)          INSTALL_DIR="${2:?}"; shift 2 ;;
    --user)         SERVICE_USER="${2:?}"; shift 2 ;;
    --port)         PORT="${2:?}"; shift 2 ;;
    --server-url)   SERVER_URL="${2:?}"; shift 2 ;;
    --agent-token)  AGENT_TOKEN_IN="${2:?}"; shift 2 ;;
    --offline)      OFFLINE_DIR="$(cd "${2:?}" && pwd)"; shift 2 ;;
    --no-service)   WITH_SERVICE=0; shift ;;
    -h|--help)      usage 0 ;;
    *)              echo "unknown option: $1" >&2; usage 64 ;;
  esac
done

[[ "$MODE" =~ ^(local|server|agent)$ ]] || die "--mode must be local, server or agent"
[[ $EUID -eq 0 ]] || die "run as root (sudo)"
[[ -r /etc/os-release ]] && . /etc/os-release
[[ "${ID:-}" == "ubuntu" ]] || log "warning: not Ubuntu (${PRETTY_NAME:-unknown}); continuing"
[[ -f "$SRC_DIR/requirements.txt" && -d "$SRC_DIR/app" ]] || die "run from the itsm-sentinel source tree"

# ------------------------------------------------------------------ OS packages + Python 3.12
PY=""
for cand in python3.13 python3.12; do command -v "$cand" >/dev/null 2>&1 && { PY="$cand"; break; }; done
if [[ -n "$OFFLINE_DIR" ]] && compgen -G "$OFFLINE_DIR/debs/*.deb" >/dev/null; then
  log "installing bundled .deb packages"
  dpkg -i "$OFFLINE_DIR"/debs/*.deb >/dev/null 2>&1 \
    || log "warning: some bundled .debs did not install (missing deps?) - see $OFFLINE_DIR/apt-packages.txt"
  for cand in python3.13 python3.12; do command -v "$cand" >/dev/null 2>&1 && { PY="$cand"; break; }; done
fi
if [[ -z "$OFFLINE_DIR" ]]; then
  log "installing OS packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq ca-certificates curl rsync >/dev/null
  if [[ -z "$PY" ]]; then
    apt-get install -y -qq python3.12 python3.12-venv >/dev/null 2>&1 \
      || die "Python 3.12 not available (Ubuntu 22.04: add the deadsnakes PPA first, or use Ubuntu 24.04 / Docker)"
    PY=python3.12
  else
    apt-get install -y -qq "${PY}-venv" >/dev/null 2>&1 || true
  fi
fi
[[ -n "$PY" ]] || die "Python >= 3.12 is required"
log "using $($PY --version)"

# ------------------------------------------------------------------ user + code
id -u "$SERVICE_USER" >/dev/null 2>&1 || {
  log "creating system user '$SERVICE_USER'"
  useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
}
log "installing code to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
rsync -a --delete \
  --exclude '.venv/' --exclude '.env' --exclude 'artifacts/' --exclude 'config/' \
  --exclude 'ms-playwright/' --exclude '__pycache__/' --exclude '.pytest_cache/' --exclude '.git/' \
  --exclude 'rosetta.zip' --exclude 'itsm-sentinel-rosetta-ready/' --exclude '*.tar' \
  "$SRC_DIR/" "$INSTALL_DIR/"
# config/ and artifacts/templates/ are seeded once, never overwritten on upgrade
mkdir -p "$INSTALL_DIR/config" "$INSTALL_DIR/artifacts/templates"
cp -rn "$SRC_DIR/config/." "$INSTALL_DIR/config/" 2>/dev/null || true   # -n: keep operator edits
if [[ -d "$SRC_DIR/artifacts/templates" ]]; then
  cp -rn "$SRC_DIR/artifacts/templates/." "$INSTALL_DIR/artifacts/templates/" 2>/dev/null || true
fi
mkdir -p "$INSTALL_DIR"/artifacts/{screenshots,reports,uploads,schema_snapshots,.home}
sed -i 's/\r$//' "$INSTALL_DIR"/deploy/*.sh
chmod 0755 "$INSTALL_DIR"/deploy/*.sh

# ------------------------------------------------------------------ Python venv + Chromium
log "creating virtualenv + installing Python packages"
[[ -x "$INSTALL_DIR/.venv/bin/python" ]] || "$PY" -m venv "$INSTALL_DIR/.venv"
PIP=("$INSTALL_DIR/.venv/bin/python" -m pip install -q --disable-pip-version-check)
if [[ -n "$OFFLINE_DIR" ]]; then
  "${PIP[@]}" --no-index --find-links "$OFFLINE_DIR/wheelhouse" -r "$INSTALL_DIR/requirements.txt"
else
  "${PIP[@]}" --upgrade pip
  "${PIP[@]}" -r "$INSTALL_DIR/requirements.txt"
fi

export PLAYWRIGHT_BROWSERS_PATH="$INSTALL_DIR/ms-playwright"
if [[ -n "$OFFLINE_DIR" ]]; then
  [[ -d "$OFFLINE_DIR/ms-playwright" ]] || die "offline bundle lacks ms-playwright/ (see README)"
  log "copying bundled Chromium"
  rsync -a "$OFFLINE_DIR/ms-playwright/" "$PLAYWRIGHT_BROWSERS_PATH/"
  [[ -f "$OFFLINE_DIR/tailwind.js" ]] && cp "$OFFLINE_DIR/tailwind.js" "$INSTALL_DIR/app/web/vendor/tailwind.js"
else
  log "installing Chromium + its OS libraries (playwright install --with-deps)"
  "$INSTALL_DIR/.venv/bin/python" -m playwright install --with-deps chromium >/dev/null
  log "bundling Tailwind for offline dashboard use"
  curl -fsSL "$TAILWIND_URL" -o "$INSTALL_DIR/app/web/vendor/tailwind.js" \
    || log "warning: Tailwind download failed - the dashboard will use the CDN"
fi

# ------------------------------------------------------------------ .env (secrets stay here, 0600)
ENV_FILE="$INSTALL_DIR/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  log "creating $ENV_FILE from .env.example"
  cp "$INSTALL_DIR/.env.example" "$ENV_FILE"
fi
set_env() {  # set_env KEY VALUE  (replace or append; value written literally)
  local key="$1" val="$2" tmp
  tmp="$(mktemp)"
  awk -v k="$key" -v v="$val" 'BEGIN{done=0} $0 ~ "^"k"=" {print k"="v; done=1; next} {print}
       END{if(!done) print k"="v}' "$ENV_FILE" > "$tmp" && cat "$tmp" > "$ENV_FILE" && rm -f "$tmp"
}
get_env() { grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- || true; }
set_env RUNNER_MODE "$MODE"
set_env SERVER_PORT "$PORT"
set_env ARTIFACTS_DIR "$INSTALL_DIR/artifacts"
set_env SQLITE_PATH "$INSTALL_DIR/artifacts/sentinel.db"
set_env PLAYWRIGHT_HEADLESS true
[[ -n "$SERVER_URL" ]] && set_env AGENT_SERVER_URL "$SERVER_URL"
[[ -n "$AGENT_TOKEN_IN" ]] && set_env AGENT_TOKEN "$AGENT_TOKEN_IN"
if [[ "$MODE" == "server" && -z "$(get_env AGENT_TOKEN)" ]]; then
  set_env AGENT_TOKEN "$("$INSTALL_DIR/.venv/bin/python" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  log "generated AGENT_TOKEN in $ENV_FILE - give it to each on-prem agent (--agent-token)"
fi
if [[ "$MODE" == "agent" ]]; then
  [[ -n "$(get_env AGENT_SERVER_URL)" && "$(get_env AGENT_SERVER_URL)" != "https://sentinel.example.com" ]] \
    || log "warning: set AGENT_SERVER_URL in $ENV_FILE"
  [[ -n "$(get_env AGENT_TOKEN)" ]] || log "warning: set AGENT_TOKEN in $ENV_FILE"
fi
chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR"
chown root:"$SERVICE_USER" "$ENV_FILE"
chmod 0640 "$ENV_FILE"

# ------------------------------------------------------------------ systemd
if [[ $WITH_SERVICE -eq 1 ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  log "installing systemd unit itsm-sentinel.service"
  sed -e "s#@INSTALL_DIR@#${INSTALL_DIR}#g" -e "s#@SERVICE_USER@#${SERVICE_USER}#g" \
    "$INSTALL_DIR/deploy/itsm-sentinel.service" > /etc/systemd/system/itsm-sentinel.service
  systemctl daemon-reload
  systemctl enable itsm-sentinel.service >/dev/null
  systemctl restart itsm-sentinel.service
  sleep 3
  systemctl --no-pager --lines=5 status itsm-sentinel.service || true
else
  log "systemd not used; start manually: sudo -u $SERVICE_USER --preserve-env=PLAYWRIGHT_BROWSERS_PATH $INSTALL_DIR/deploy/entrypoint.sh"
fi

if [[ "$MODE" == "agent" ]]; then
  log "done. Agent polls $(get_env AGENT_SERVER_URL); logs: journalctl -u itsm-sentinel -f"
else
  log "done. Dashboard: http://$(hostname -I 2>/dev/null | awk '{print $1}'):${PORT}/  (RUNNER_MODE=$MODE)"
fi
