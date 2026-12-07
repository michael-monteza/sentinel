# Project Sentinel (`itsm-sentinel`) — Claude Code Phase Prompts

> **Workflow Instructions:**
> 1. Ensure `CLAUDE.md`, `ARCHITECTURE.md`, `.claude/rules/`, `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx`, and `rosetta.zip` are in your project root directory.
> 2. Open your terminal in that directory, run `claude`, and execute **one phase at a time**.
> 3. Run `/compact` in Claude Code after each phase passes verification before pasting the next prompt.

---

## Phase 1: Project Scaffold & Flexible Excel Engine

```text
Read `CLAUDE.md`, `ARCHITECTURE.md`, and `.claude/rules/excel-reporting.md`.

Scaffold the `itsm-sentinel` folder structure (`app/core`, `app/runners`, `app/api`, `app/web`, `config/profiles`, `config/scenarios`, `artifacts/uploads`, `artifacts/screenshots`, `artifacts/reports`, `artifacts/schema_snapshots`, `tests`), `requirements.txt`, `.env.example`, and a sample client profile `config/profiles/default.json`.

Then implement `app/core/excel_handler.py` using dynamic header and sheet detection (never hardcode sheet names or column letters) so it works with `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx` as well as any future customer UAT `.xlsx` template. Ensure it:
1. Parses executable test sheets, step numbers, process titles, scenarios, step instructions, and expected outputs into Pydantic models.
2. Exports timestamped `.xlsx` reports (`artifacts/reports/Sentinel_UAT_Results_{run_id}.xlsx`) preserving original workbook formatting, updating row Status/Dates, recalculating summary totals, and creating an `Evidence` worksheet with embedded PNG proof thumbnails (`320x180`).
3. Includes unit tests in `tests/test_excel_handler.py` using mock results and dummy PNGs.

Run `pytest tests/test_excel_handler.py` and confirm all tests pass.
```

---

## Phase 2: Hybrid Playwright Engine, Rosetta REST Client & Dynamic Form Filler

```text
Read `CLAUDE.md` and `.claude/rules/ivanti-selectors.md`. Also inspect `rosetta.zip` in the root directory—specifically `rosetta/poc/ivanti_client.py`, `rosetta/delete_computers.py`, `rosetta/poc/cleanup.py`, and `rosetta/FINDINGS.md`—which contain our proven Python implementation and API behavior notes for Ivanti Neurons for ITSM.

1. Implement `app/core/ivanti_api.py` as an async `httpx` client adapting the proven patterns from `rosetta`:
   - Accept dynamic `base_url` and credentials per run/profile, supporting both `api_key` (`Authorization: rest_api_key=<key>`) and `session` (`POST /api/rest/authentication/login`) auth modes across On-Premise (`/HEAT/api/odata/...`) and Cloud tenants.
   - Handle Ivanti's real-world HTTP quirks: `HTTP 204` empty search responses, `HTTP 400 ISM_4000` ("cannot be found in the business object" / "Invalid key") as Not Found, `$top <= 100` paging limits, and `$metadata` 404 fallback.
   - Support querying `ServiceReqTemplateParams`, validation picklists, `Journal#Email` verification, and marker-scoped `[AUTO-TEST]` cleanup (never retrying timed-out POSTs blindly without searching first).
   - Provide graceful fallback when API credentials are omitted so UI-only runs still execute.
2. Implement `app/runners/base_runner.py` with isolated Playwright `BrowserContext` (`1920x1080`, `ignore_https_errors=True`), dynamic URL login + role switcher, 20-second step timeouts, async `on_event` telemetry callbacks, and full-page PNG proof screenshots on every step (`PASSED` and `FAILED`).
3. Implement `app/runners/dynamic_sr_filler.py` to load profile overrides first, discover visible mandatory fields dynamically (text, combo/picklist, date, checkbox), pause 500ms after dropdown changes for conditional field cascades, re-scan, and emit `SCHEMA_DRIFT` alerts when fields change relative to `artifacts/schema_snapshots/`.
4. Implement `app/runners/scenario_dispatcher.py` to map parsed UAT rows or custom JSON scenario files (`config/scenarios/`) to reusable Ivanti UI/API action primitives (skipping Windows-only EPM desktop rows gracefully with `INFO` on Linux).
5. Write offline unit tests in `tests/test_ivanti_api.py` and `tests/test_scenario_dispatcher.py` (covering `204` searches, `400 ISM_4000` not-found handling, and dynamic form scanning) and run `pytest`.
```

---

## Phase 3: FastAPI Orchestrator, Template Upload, WebSockets & Polling Agent

```text
Read `CLAUDE.md` and `ARCHITECTURE.md`.

Implement the orchestration layer and remote polling agent:
1. `app/core/database.py`: SQLite (`aiosqlite`) persistence for uploaded UAT templates, client profiles, test runs, step event logs, and screenshot artifact paths.
2. `app/core/orchestrator.py`: Multi-target run orchestrator with per-`target_url` concurrency locking (allowing parallel runs across different customer URLs while preventing collisions on the same URL), supporting both `RUNNER_MODE=local` (in-process Playwright execution) and `RUNNER_MODE=server` (queuing jobs for remote on-premise agents).
3. `app/api/routes.py` & `app/main.py`:
   - `POST /api/templates/upload`: Upload any UAT `.xlsx` file, parse its executable sheets/steps, and return sheet metadata.
   - `GET /api/profiles` & `POST /api/profiles`: Manage reusable customer profiles (`base_url`, auth mode, role mappings, overrides).
   - `POST /api/runs/start` & `POST /api/runs/{run_id}/stop`: Start/abort runs with dynamic `target_url`, runtime session credentials (never persisted to disk), selected sheets/scenarios, and `auto_cleanup` flag.
   - `GET /api/runs`, `GET /api/runs/{run_id}`, and `GET /api/runs/{run_id}/export` (downloads populated `.xlsx` report with embedded screenshots).
   - Agent routes (`POST /api/agent/poll`, `POST /api/agent/events`, `POST /api/agent/upload-screenshot`) secured via `X-Agent-Token`.
   - WebSocket `/ws/logs/{run_id}` broadcasting live step JSON events to connected browsers.
4. `app/agent.py`: Standalone polling worker for customer on-premise LANs (`RUNNER_MODE=agent`) that polls the central server over outbound HTTPS, runs Playwright locally against the target Ivanti URL using local `.env` credentials, and uploads live step events and PNG proof screenshots.
5. Add integration tests in `tests/test_api_and_agent.py` verifying template upload, WebSocket log streaming, and agent polling, and run `pytest`.
```

---

## Phase 4: Single-Page Multi-Target Web Dashboard

```text
Read `CLAUDE.md` and `ARCHITECTURE.md`.

Build `app/web/index.html` for Project Sentinel using Tailwind CSS CDN and Vanilla JS (zero build step), served by FastAPI at `/`:
1. **Target & Profile Bar:** Input field for any Target Ivanti URL, dropdown to load/save Client Profiles, and runtime session credential inputs (Username, Password, Role, optional API Key—held in memory for the run only).
2. **Dynamic UAT Workbook Loader:** Drag-and-drop `.xlsx` uploader (calling `POST /api/templates/upload`) plus a selector for pre-loaded templates, dynamically rendering checkboxes for all detected test sheets and step counts.
3. **Run Controls & Live KPIs:** `Auto-Cleanup [AUTO-TEST] Records` toggle, `Start Test Run` / `Abort Run` buttons, and live KPI cards (`Passed`, `Failed`, `Pending`, `Pass %`, and `Schema Drift Alerts`).
4. **Live WebSocket Log Console:** Auto-scrolling execution table wired to `/ws/logs/{run_id}` showing Timestamp, Sheet, Step #, Process Step, Status badge (`RUNNING`, `PASSED`, `FAILED`, `SCHEMA_DRIFT`, `INFO`), Duration (ms), status filter pills (`All`, `Failed`, `Schema Drift`), and a clickable **Proof Screenshot** thumbnail button opening a full-resolution lightbox modal.
5. **History & Export:** Run history selector and a prominent **Download UAT Report (.xlsx)** button.
```

---

## Phase 5: Ubuntu CLI & Air-Gapped Docker Packaging

```text
Read `CLAUDE.md` and `ARCHITECTURE.md`.

Create production deployment artifacts supporting all 5 topologies (Local, Internal VM, Cloud + Outbound Agent, VPN Tunnel, and Air-Gapped Offline Bundle):
1. `Dockerfile`: Multi-mode image based on `mcr.microsoft.com/playwright/python` with all Python and Chromium dependencies pre-installed so it can run as `RUNNER_MODE=local`, `server`, or `agent`, and be exported via `docker save -o itsm-sentinel.tar` for air-gapped customer environments.
2. `docker-compose.yml`: Configures persistent volumes for `./artifacts` and `./config`, environment variables, and exposes port `8000`.
3. `deploy/install_ubuntu.sh` & `deploy/itsm-sentinel.service`: Automated setup script and `systemd` unit file for running natively on a headless/CLI-only Ubuntu Server.
4. `README.md`: Concise operator guide covering all 5 deployment setups, onboarding new customer URLs/UAT `.xlsx` workbooks, and air-gapped `.tar` deployment instructions.
```
