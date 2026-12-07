# Project Sentinel — Phased Implementation Roadmap

Execute one phase per Claude Code session. Run `/compact` between phases.

## Phase 1: Scaffold & Excel Engine
- **Scope:** Directory structure, `requirements.txt`, `.env.example`, `config/sr_overrides.json`, `app/core/excel_handler.py`, and `tests/test_excel_handler.py`.
- **Prompt:**
  > Read `CLAUDE.md`, `ARCHITECTURE.md`, and `.claude/rules/excel-reporting.md`. Scaffold the `itsm-sentinel` folder structure, `requirements.txt`, `.env.example`, and default `config/sr_overrides.json`. Then implement `app/core/excel_handler.py` to parse `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx`, export timestamped `.xlsx` reports with updated `Summary` counts, and embed PNG proof thumbnails into an `Evidence` worksheet. Verify with `pytest tests/test_excel_handler.py`.

## Phase 2: Hybrid Playwright & Ivanti REST Execution Engine
- **Scope:** `app/core/ivanti_api.py`, `app/runners/base_runner.py`, `app/runners/dynamic_sr_filler.py`, and module runners (`incident_runner.py`, `sr_runner.py`, `itam_runner.py`).
- **Prompt:**
  > Read `CLAUDE.md` and `.claude/rules/ivanti-selectors.md`. Implement `app/core/ivanti_api.py` for Ivanti OData/REST queries (`ServiceReqTemplateParams`, picklists, `Journal#Email` checks, `[AUTO-TEST]` cleanup) with fallback when no API key is set. Then implement `app/runners/base_runner.py`, `dynamic_sr_filler.py` (with `SCHEMA_DRIFT` detection), and the Incident, Service Request, and ITAM runners emitting async `on_event` callbacks and capturing full-page screenshots on every step.

## Phase 3: FastAPI Orchestrator, WebSockets & Polling Agent
- **Scope:** `app/core/database.py`, `app/core/orchestrator.py`, `app/api/routes.py`, `app/main.py`, and `app/agent.py`.
- **Prompt:**
  > Read `CLAUDE.md` and `ARCHITECTURE.md`. Implement SQLite persistence (`aiosqlite`), the run orchestrator with concurrency locking, FastAPI REST routes (`/api/runs/*`, `/api/agent/*`), WebSocket `/ws/logs/{run_id}`, and `app/agent.py` for outbound HTTPS polling in `RUNNER_MODE=agent`. Add integration tests verifying `local` and `server`/`agent` flows.

## Phase 4: Single-Page Web Dashboard
- **Scope:** `app/web/index.html`.
- **Prompt:**
  > Read `CLAUDE.md` and `ARCHITECTURE.md`. Build `app/web/index.html` for Project Sentinel using Tailwind CSS CDN and Vanilla JS. Include target URL and session credential inputs, checkboxes for all 8 UAT sheets, `Auto-Cleanup` toggle, `Start`/`Abort` controls, live KPI cards, auto-scrolling WebSocket log table with status filters (`All`, `Failed`, `Schema Drift`), a proof screenshot lightbox modal, and `.xlsx` report download.

## Phase 5: Ubuntu CLI & Air-Gapped Docker Packaging
- **Scope:** `Dockerfile`, `docker-compose.yml`, `deploy/install_ubuntu.sh`, `deploy/itsm-sentinel.service`, and `README.md`.
- **Prompt:**
  > Read `CLAUDE.md` and `ARCHITECTURE.md`. Create a multi-mode `Dockerfile` based on `mcr.microsoft.com/playwright/python` (ready for `docker save -o itsm-sentinel.tar` air-gapped transfer), `docker-compose.yml`, an Ubuntu CLI setup script + `systemd` service (`itsm-sentinel.service`) in `deploy/`, and a concise `README.md` covering all 5 deployment setups.
