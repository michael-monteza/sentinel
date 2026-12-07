# Project Sentinel (`itsm-sentinel`) — Complete Phased Claude Code Prompts

Execute each phase sequentially inside **Claude Code**. After completing and verifying a phase, run `/compact` in your Claude Code session before pasting the next prompt.

## Pre-Flight Checklist

Before pasting Phase 1, verify your working folder contains:

* `CLAUDE.md`

* `ARCHITECTURE.md`

* `.claude/rules/ivanti-selectors.md`

* `.claude/rules/excel-reporting.md`

* `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx` (baseline UAT template)

* `rosetta.zip` (prototype Ivanti REST API client)

## Phase 1: Scaffold, Profile Configs & Flexible Excel Engine

```
Read `CLAUDE.md`, `ARCHITECTURE.md`, and `.claude/rules/excel-reporting.md`. 

Scaffold the `itsm-sentinel` project folder structure (`app/core/`, `app/runners/`, `app/api/`, `app/web/`, `config/profiles/`, `config/scenarios/`, `artifacts/templates/`, `artifacts/screenshots/`, `artifacts/reports/`, `artifacts/schema_snapshots/`, `tests/`), `requirements.txt`, `.env.example`, default `config/sr_overrides.json`, and a sample client profile `config/profiles/default_ivanti.json`.

Then implement `app/core/excel_handler.py` to:
1. Dynamically parse ANY uploaded `.xlsx` UAT workbook (using `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx` as our baseline test fixture) by fuzzy-matching column headers (`No.`, `Business Process Steps`, `Module`, `Steps`, `Scenario`, `Expected Output`, `Status`) and preserving exact worksheet names (including leading/trailing whitespace).
2. Auto-detect all executable test worksheets (skipping rollup/summary tabs) and return structured Pydantic models.
3. Export timestamped `.xlsx` reports (`artifacts/reports/Sentinel_UAT_Results_{run_id}.xlsx`) that populate the detected `Status` column (`PASSED` / `FAILED`), update `Start Date`/`End Date`, recalculate `Summary` sheet totals if present, and embed scaled PNG proof thumbnails (`320x180`) into a dedicated `Evidence` worksheet.

Write comprehensive unit tests in `tests/test_excel_handler.py` testing both the baseline NSC workbook and a custom-column mock workbook, then run `pytest tests/test_excel_handler.py` to verify everything passes.

```

## Phase 2: Hybrid Playwright Engine, Rosetta REST Client & Dynamic SR Filler

```
Read `CLAUDE.md` and `.claude/rules/ivanti-selectors.md`. Also extract and inspect `rosetta.zip` (`rosetta/poc/ivanti_client.py`, `rosetta/poc/cleanup.py`, and `rosetta/FINDINGS.md`) in the root directory—it contains our working Python prototype for calling Ivanti ITSM REST APIs across both On-Premise (HEAT) and Cloud tenants.

Implement the URL-agnostic execution engine in `app/core/ivanti_api.py` and `app/runners/`:
1. `app/core/ivanti_api.py`: Refactor and integrate the proven REST client from `rosetta.zip` into an async `httpx` client accepting dynamic `base_url`, `auth_mode` (`api_key` or `session`), and credentials/API key at runtime. Preserve all Ivanti OData guardrails from `rosetta/FINDINGS.md` (`HTTP 204` empty search handling, `HTTP 400 ISM_4000` not-found handling, `$top <= 100` paging limit, guarded `POST` retry checks, and marker-scoped cleanup), and add helpers for `ServiceReqTemplateParams`, validation picklists, and `Journal#Email` verification.
2. `app/runners/base_runner.py`: Async Playwright engine accepting any target `base_url` and session credentials at runtime. Use isolated `BrowserContext` (`1920x1080`, `ignore_https_errors=True`), resilient non-ExtJS locators, dynamic role switching (`Self Service`, `Service Desk Analyst`, `Resolver`), full-page PNG screenshot capture on EVERY step (`PASSED` and `FAILED`), and an async `on_event(event_dict)` telemetry callback.
3. `app/runners/dynamic_sr_filler.py`: Metadata-driven dynamic Service Request form filler. Load `config/sr_overrides.json` first; for all remaining visible mandatory fields, detect field types (text, combo/picklist, date, checkbox), fill dynamically, wait `500ms` for conditional field cascades, re-scan, and emit a `SCHEMA_DRIFT` alert if fields changed compared to `artifacts/schema_snapshots/{host_slug}_{offering_slug}.json`.
4. `app/runners/scenario_dispatcher.py` + module handlers (`incident_runner.py`, `sr_runner.py`, `itam_runner.py`): Map parsed Excel `Business Process Steps` / `Scenario` rows to reusable Ivanti workflow actions, while also supporting custom JSON step definitions from `config/scenarios/*.json`. Gracefully skip desktop-only EPM discovery steps on Linux hosts with an `INFO` log.

Write unit tests in `tests/test_ivanti_api.py`, `tests/test_dynamic_sr_filler.py`, and `tests/test_scenario_dispatcher.py` covering `HTTP 204`/`ISM_4000` edge cases and mock form fixtures, then verify with `pytest`.

```

## Phase 3: FastAPI Orchestrator, Template Upload, WebSockets & Polling Agent

```
Read `CLAUDE.md` and `ARCHITECTURE.md`. 

Implement the orchestration server and remote polling worker in `app/core/database.py`, `app/core/orchestrator.py`, `app/api/routes.py`, `app/main.py`, and `app/agent.py`:
1. `app/core/database.py`: SQLite (`aiosqlite`) persistence for test runs (storing target URL, template filename, status, timestamps), step telemetry logs, and screenshot artifact paths.
2. `app/core/orchestrator.py`: Per-target-URL concurrency lock (allowing parallel runs across different URLs while preventing collisions on the same environment), supporting both `RUNNER_MODE=local` (in-process Playwright execution) and `RUNNER_MODE=server` (queuing runs for remote agents).
3. `app/api/routes.py`:
   - `POST /api/templates/upload` (accepts any `.xlsx` UAT workbook, validates it via `excel_handler.py`, and returns detected sheets and step counts)
   - `GET /api/profiles` & `POST /api/profiles` (manage saved target URLs, auth modes, and role mappings in `config/profiles/`)
   - `POST /api/runs/start` (accepts `target_url`, `template_id`, `selected_sheets`, runtime credentials/API key kept in memory only, and `auto_cleanup` boolean)
   - `POST /api/runs/{run_id}/stop`
   - `GET /api/runs` & `GET /api/runs/{run_id}`
   - `GET /api/runs/{run_id}/export` (downloads populated `.xlsx` UAT report with embedded PNG proof)
   - Agent endpoints: `POST /api/agent/poll`, `POST /api/agent/events`, `POST /api/agent/upload-screenshot` (secured via `X-Agent-Token`)
   - WebSocket `/ws/logs/{run_id}` streaming live JSON step events to the web UI.
4. `app/agent.py`: Standalone polling worker for on-premise/firewalled customer networks (`RUNNER_MODE=agent`) that polls the central server over outbound HTTPS, runs Playwright + REST checks locally against the target Ivanti URL using local `.env` credentials, and uploads live step events and PNG proof screenshots.

Add integration tests in `tests/test_api_and_agent.py` verifying template upload, `local` execution flow, and `server`/`agent` polling flow, then run `pytest`.

```

## Phase 4: Single-Page Web Dashboard UI

```
Read `CLAUDE.md` and `ARCHITECTURE.md`. 

Build `app/web/index.html` for Project Sentinel (`itsm-sentinel`) using Tailwind CSS CDN and Vanilla JS (served by FastAPI at `/`):
1. **Environment & Template Configuration:**
   - Editable **Target Ivanti URL** input + **Client Profile** selector/saver dropdown.
   - **Drag-and-drop `.xlsx` UAT Template uploader** (plus quick-select for previously uploaded templates) that dynamically renders checkboxes for all auto-detected sheets and step counts.
   - Runtime session credential & optional REST API Key inputs (never persisted to disk) and an `Auto-Cleanup [AUTO-TEST] Tickets` toggle.
   - `Start Test Run` and `Abort Run` controls.
2. **Real-Time KPI Summary Cards:** Live counters for `Passed`, `Failed`, `Pending`, `Pass Rate %`, and `Schema Drift Alerts`.
3. **Live Execution Log Console:** Auto-scrolling table connected to `/ws/logs/{run_id}` displaying Timestamp, Sheet Name, Step #, Process Step, Status badge (`RUNNING`, `PASSED`, `FAILED`, `SCHEMA_DRIFT`, `INFO`), Duration (ms), and a clickable **Proof Screenshot** thumbnail/lightbox modal on every row, plus status filter pills (`All`, `Failed Only`, `Schema Drift`).
4. **History & Export:** Run history selector to inspect past executions and a prominent **Download Populated UAT Report (.xlsx)** button.

```

## Phase 5: Ubuntu CLI Deployment & Air-Gapped Docker Packaging

```
Read `CLAUDE.md` and `ARCHITECTURE.md`. 

Create production deployment artifacts for **Project Sentinel** (`itsm-sentinel`):
1. `Dockerfile`: Multi-mode image based on `mcr.microsoft.com/playwright/python` with all Python and Chromium dependencies pre-installed so it can run in `local`, `server`, or `agent` mode and be exported via `docker save -o itsm-sentinel.tar` for air-gapped customer networks.
2. `docker-compose.yml`: Configures persistent volume mounts for `./artifacts` and `./config`, environment variables from `.env`, and exposes port `8000`.
3. `deploy/install_ubuntu.sh` and `deploy/itsm-sentinel.service`: Automated installation script and `systemd` unit file for running headless on a CLI-only Ubuntu Server.
4. `README.md`: Clear operator guide covering quickstart, uploading custom `.xlsx` UAT scripts, configuring `sr_overrides.json`, and deploying across all 5 supported topologies (Local Workstation, Internal VM, Cloud + Outbound Agent, Cloud + VPN Tunnel, and Air-Gapped `.tar` Bundle).

```