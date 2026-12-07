# Project Sentinel (`itsm-sentinel`) — Flexible Ivanti Neurons for ITSM Automated UAT Runner

## Purpose & Stack
Multi-tenant, scenario-agnostic automated functional testing dashboard and execution engine for Ivanti Neurons for ITSM (HEAT architecture). Accepts **any customer UAT Excel workbook** (using `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx` as the baseline reference template) and **any target Ivanti URL** at runtime, executes Playwright UI + REST API checks, captures full-page PNG proof screenshots on every step, and exports populated `.xlsx` UAT reports.

- **Backend:** Python 3.12, FastAPI, Uvicorn, WebSockets, SQLite (`aiosqlite`)
- **Execution:** Playwright (`playwright.async_api`), `httpx`, `openpyxl`, `pydantic`
- **Frontend:** Single-page HTML + Tailwind CSS (CDN) + Vanilla JS (no Node build step)
- **Topology Flag:** `RUNNER_MODE` (`local` | `server` | `agent`)
- **Reference Prototype:** `rosetta.zip` (`rosetta/poc/ivanti_client.py`, `rosetta/delete_computers.py`, `rosetta/FINDINGS.md`) contains proven Ivanti OData/REST client logic and real-world API behavior notes.

## Project Structure
- `app/core/`: Dynamic Excel schema mapper/writer, SQLite state, orchestrator queue, Ivanti REST client
- `app/runners/`: Playwright base engine, dynamic Service Request form filler, intent-based step interpreter
- `app/api/`: FastAPI REST endpoints (including UAT `.xlsx` template upload), agent polling routes, WebSocket log streamer
- `app/web/`: Single-page dashboard (`index.html`)
- `config/`: `profiles/` (per-client URL, role mappings, and `sr_overrides.json`)
- `artifacts/`: Runtime outputs (`uploads/`, `screenshots/`, `reports/`, `schema_snapshots/`)

## Hard Rules
- **Zero Hardcoded URLs or Customer Names:** Never hardcode `nscitamitsmapp.nsc.gov.ph`, `sititsm1.domainlocal.com`, or NSC-specific sheet names in Python code. Target URLs, roles, and UAT `.xlsx` files must be dynamically injected via UI upload, API payload, or `config/profiles/<client>.json`.
- **No Hardcoded ExtJS IDs:** Ivanti generates dynamic `ext-gen` IDs. Always locate elements by visible text, `aria-label`, `data-qtip`, or role attributes.
- **Proven Ivanti REST Quirks (from `rosetta/FINDINGS.md`):**
  - Support both `api_key` (`Authorization: rest_api_key=<key>`) and `session` (`POST /api/rest/authentication/login`) auth modes.
  - Treat `HTTP 204` on `$filter` searches as an empty result list (`[]`).
  - Treat `HTTP 400` with `code: "ISM_4000"` and `"cannot be found in the business object"` or `"Invalid key"` as Record Not Found (Ivanti 2025.4 on-prem returns 400 instead of 404).
  - Cap `$top` at `100` (Ivanti rejects `$top > 100` with `ISM_4000`).
  - Do not rely on `/api/odata/$metadata` (returns `404 ISM_4004` on hardened on-prem tenants); fall back to sample records (`$top=1`) or DOM scanning.
- **Flexible Scenario & Workbook Parsing:** Detect columns dynamically by fuzzy header matching (`Step`, `Scenario`, `Steps`, `Expected Output`, `Status`, `Module`) across any uploaded `.xlsx` workbook, and map step descriptions to modular action handlers or custom JSON/YAML test flows.
- **Dynamic Service Request Forms:** Never hardcode Request Offering parameters. Discover visible fields dynamically at runtime and apply profile-specific overrides first.
- **Browser Isolation & Timeouts:** Use a fresh Playwright `BrowserContext` (`1920x1080`, `ignore_https_errors=True`) per run and enforce a 20-second timeout per step.
- **Mandatory Proof Capture:** Capture full-page PNG screenshots on both `PASSED` and `FAILED` steps and embed thumbnails into the exported `.xlsx` report.
- **Modularity:** Keep Python files under 250 lines. Never store credentials or API keys in code or `.md` files.

## Commands
- Start server (`local` or `server` mode): `uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`
- Start remote polling worker (`agent` mode): `RUNNER_MODE=agent python -m app.agent`
- Run test suite: `pytest tests/`

## Reference Docs
- See `ARCHITECTURE.md` for the 5 deployment topologies, multi-tenant profile design, and WebSocket/Agent schemas.
- See `PHASE_PROMPTS.md` for phase-by-phase build prompts and acceptance criteria.
