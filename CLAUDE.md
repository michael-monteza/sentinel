# Project Sentinel (`itsm-sentinel`) — Ivanti Neurons for ITSM Automated UAT Runner

## Purpose & Stack
Automated functional testing dashboard and execution engine for Ivanti Neurons for ITSM (HEAT architecture, default URL: `http://nscitamitsmapp.nsc.gov.ph/HEAT/Default.aspx`). Parses `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx`, runs Playwright UI + REST API checks, captures full-page PNG proof screenshots on every step, and exports populated `.xlsx` UAT reports.

- **Backend:** Python 3.12, FastAPI, Uvicorn, WebSockets, SQLite (`aiosqlite`)
- **Execution:** Playwright (`playwright.async_api`), `httpx`, `openpyxl`, `pydantic`
- **Frontend:** Single-page HTML + Tailwind CSS (CDN) + Vanilla JS (no Node build step)
- **Topology Flag:** `RUNNER_MODE` (`local` | `server` | `agent`)

## Project Structure
- `app/core/`: Excel parser/writer, SQLite state, orchestrator queue, Ivanti REST client
- `app/runners/`: Playwright base engine, dynamic Service Request form filler, module runners
- `app/api/`: FastAPI REST endpoints, agent polling routes, WebSocket log streamer
- `app/web/`: Single-page dashboard (`index.html`)
- `config/`: `sr_overrides.json` for custom Service Request field values
- `artifacts/`: Runtime outputs (`screenshots/`, `reports/`, `schema_snapshots/`)

## Hard Rules
- **No Hardcoded ExtJS IDs:** Ivanti generates dynamic `ext-gen` IDs. Always locate elements by visible text, `aria-label`, `data-qtip`, or role attributes.
- **Dynamic Service Request Forms:** Never hardcode Request Offering parameters. Discover visible fields dynamically at runtime and apply `config/sr_overrides.json` overrides first.
- **Browser Isolation & Timeouts:** Use a fresh Playwright `BrowserContext` (`1920x1080`, `ignore_https_errors=True`) per run and enforce a 20-second timeout per step.
- **Mandatory Proof Capture:** Capture full-page PNG screenshots on both `PASSED` and `FAILED` steps and embed thumbnails into the exported `.xlsx` report.
- **Modularity:** Keep Python files under 250 lines. Never store credentials or API keys in code or `.md` files; read them from `.env` or runtime session payloads.

## Commands
- Start server (`local` or `server` mode): `uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`
- Start remote polling worker (`agent` mode): `RUNNER_MODE=agent python -m app.agent`
- Run test suite: `pytest tests/`

## Reference Docs
- See `ARCHITECTURE.md` for the 5 deployment topologies and WebSocket/Agent payload schemas.
- See `docs/ROADMAP.md` for phase-by-phase build tasks and acceptance criteria.
