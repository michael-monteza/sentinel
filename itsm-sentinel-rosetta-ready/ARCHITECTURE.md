# Project Sentinel — Flexible Multi-Tenant Architecture & Deployment Modes

## Four-Tier Event-Driven Design
1. **Presentation Layer (`app/web/index.html`):** Single-page web UI allowing users to enter any target Ivanti URL, upload any UAT `.xlsx` workbook (or select a saved client profile), choose specific worksheets/scenarios, watch live WebSocket logs, and preview PNG screenshots.
2. **Orchestration Layer (`app/api/` & `app/core/orchestrator.py`):** FastAPI server managing per-URL concurrency locks (allowing parallel runs across different customer URLs while preventing collisions on the same URL), dynamic Excel ingestion, and WebSocket event broadcasting.
3. **Hybrid Execution Engine (`app/runners/` & `app/core/ivanti_api.py`):**
   - **Action & Intent Dispatcher:** Maps natural-language UAT rows (e.g., *Login*, *Create Incident*, *On Hold*, *Resolve*, *Service Request*, *Link CI*) or custom JSON scenario definitions to reusable Playwright workflows.
   - **UI Worker (Playwright):** Runs headless Chromium (`1920x1080`), dynamically switches roles based on sheet/profile metadata, fills changing forms, and captures PNG evidence.
   - **API Client (`httpx`, adapted from `rosetta/poc/ivanti_client.py`):** Supports both API-key and session-login authentication across On-Premise (`/HEAT/api/odata/...`) and Cloud tenants, handles Ivanti's `204` empty-search and `400 ISM_4000` not-found responses, verifies `Journal#Email` outgoing notifications, and cleans up `[AUTO-TEST]` records safely.
4. **Persistence (`artifacts/` & SQLite):** Stores uploaded UAT templates, client profiles, run history, step telemetry, PNG proof screenshots, and output `.xlsx` reports.

## Client Profiles & Dynamic Scenario Handling
- **Target Profiles (`config/profiles/<profile_name>.json`):** Stores reusable customer presets (Base URL, Auth Mode `api_key` | `session`, Role Labels like `Self Service` vs. `Service Desk Analyst`, API Key/Session env refs, and Service Request field overrides). Users can also run ad-hoc tests by typing any URL and uploading any `.xlsx` file directly in the dashboard.
- **Custom Scenarios:** Supports three ways to define test scenarios without touching Python code:
  1. **Standard/Custom UAT `.xlsx` Upload:** Any Excel workbook following standard UAT columns (`No.`, `Business Process Steps` / `Scenario`, `Steps`, `Expected Output`, `Status`).
  2. **JSON Scenario Definitions (`config/scenarios/*.json`):** Structured step-by-step action sequences (`navigate`, `login_role`, `fill_form`, `set_status`, `assert_journal_email`) for edge-case customer workflows.
  3. **Live Form Discovery:** Automatically adapts when customers add, rename, or conditionally hide fields on Request Offerings.

## Supported Deployment Topologies (Unified Codebase)
| Setup | `RUNNER_MODE` | Dashboard Host | Playwright Host | Connectivity |
| :--- | :--- | :--- | :--- | :--- |
| **1. Local Workstation** | `local` | Local PC | Local PC | Local LAN/VPN to target Ivanti URL |
| **2. Internal Server VM** | `local` | Internal Ubuntu/Win VM | Same Internal VM | Direct internal LAN to target Ivanti URL |
| **3. Cloud + On-Prem Agent** | `server` + `agent` | Cloud Ubuntu Server | Customer LAN Machine | Outbound HTTPS (443) poll from agent to cloud |
| **4. Cloud + VPN/Tunnel** | `local` | Cloud Ubuntu Server | Cloud Ubuntu Server | Site-to-Site VPN / Tailscale / WireGuard |
| **5. Air-Gapped Bundle** | `local` | Customer Offline Host | Same Offline Host | Zero internet (`docker save` `.tar` archive) |

## Real-Time Telemetry & Polling Schemas

### WebSocket Event Payload (`/ws/logs/{run_id}`)
```json
{
  "run_id": "run_20261205_231500",
  "target_url": "https://itsm-uat.example.com/HEAT/Default.aspx",
  "timestamp": "2026-12-05T23:15:12Z",
  "sheet": "Incident (ServiceDesk)",
  "step_no": 3,
  "process_step": "Creating an Incident Using a Blank Form",
  "status": "PASSED",
  "duration_ms": 1840,
  "message": "Incident #10492 created; Journal#Email verified.",
  "screenshot_url": "/artifacts/screenshots/run_20261205_231500/step_03_pass.png"
}
```
*Allowed `status` values:* `RUNNING`, `PASSED`, `FAILED`, `SCHEMA_DRIFT`, `INFO`.

### Remote Agent Polling Flow (`RUNNER_MODE=agent`)
1. `POST /api/agent/poll` (Header: `X-Agent-Token`) -> Returns next `PENDING` job payload (including target URL, uploaded `.xlsx` metadata, and scenario instructions) or `204 No Content`.
2. Agent executes Playwright locally against the target Ivanti URL using local `.env` credentials.
3. `POST /api/agent/events` -> Streams step JSON events to cloud server, which relays them to `/ws/logs/{run_id}`.
4. `POST /api/agent/upload-screenshot` -> Multipart upload of PNG proof files to cloud `artifacts/screenshots/{run_id}/`.
