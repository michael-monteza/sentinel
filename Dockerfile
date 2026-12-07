# Project Sentinel (itsm-sentinel) - one image for RUNNER_MODE=local | server | agent.
#
# Build (internet needed once):   docker build -t itsm-sentinel:latest .
# Air-gapped export / import:     docker save -o itsm-sentinel.tar itsm-sentinel:latest
#                                 docker load -i itsm-sentinel.tar
# The base image already contains Chromium + all its OS libraries; the Playwright pip version
# below MUST equal the image tag so no browser download is ever needed at runtime.
ARG PLAYWRIGHT_VERSION=1.65.3
FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble

ARG PLAYWRIGHT_VERSION
ARG TAILWIND_URL=https://cdn.tailwindcss.com/3.4.17

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    SENTINEL_APP_DIR=/app \
    SENTINEL_DEFAULTS_DIR=/opt/sentinel-defaults \
    RUNNER_MODE=local \
    SERVER_HOST=0.0.0.0 \
    SERVER_PORT=8000 \
    PLAYWRIGHT_HEADLESS=true

WORKDIR /app

# Python dependencies (pinned Playwright = the browsers baked into the base image).
COPY requirements.txt .
RUN python3 -m pip install -r requirements.txt "playwright==${PLAYWRIGHT_VERSION}" \
 && python3 -m playwright install chromium

COPY app ./app
COPY config ./config
COPY deploy ./deploy
COPY artifacts/templates ./artifacts/templates

# Bundle Tailwind so the dashboard renders with zero internet access (air-gapped setups), keep
# pristine copies of config/templates to seed empty volumes, and hand /app to the runtime user.
RUN python3 -c "import urllib.request,sys; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" \
        "${TAILWIND_URL}" /app/app/web/vendor/tailwind.js \
 && mkdir -p "${SENTINEL_DEFAULTS_DIR}/artifacts" \
 && cp -r /app/config "${SENTINEL_DEFAULTS_DIR}/config" \
 && cp -r /app/artifacts/templates "${SENTINEL_DEFAULTS_DIR}/artifacts/templates" \
 && mkdir -p /app/artifacts/screenshots /app/artifacts/reports /app/artifacts/uploads \
             /app/artifacts/schema_snapshots \
 && sed -i 's/\r$//' /app/deploy/*.sh && chmod 0755 /app/deploy/*.sh \
 && chown -R pwuser:pwuser /app

# Non-root runtime user shipped with the Playwright image (uid 1000).
USER pwuser

EXPOSE 8000
VOLUME ["/app/artifacts", "/app/config"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD \
  python3 -c "import os,sys,urllib.request; m=os.environ.get('RUNNER_MODE','local'); \
sys.exit(0) if m=='agent' else urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('SERVER_PORT','8000'), timeout=4)"

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
