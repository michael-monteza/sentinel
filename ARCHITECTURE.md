# Project Sentinel — System Architecture & Deployment Modes

## Four-Tier Event-Driven Design
1. **Presentation Layer (`app/web/index.html`):** Single-page web UI with module checkboxes, runtime credential inputs, KPI cards, WebSocket live log console, and screenshot lightbox.
2. **Orchestration Layer (`app/api/` & `app/core/orchestrator.py`):** FastAPI server managing a concurrency lock (one active run per target URL), Excel test ingestion, and WebSocket event broadcasting.
3. **Hybrid Execution Engine (`app/runners/` & `app/core/ivanti_api.py`):**
   - **UI Worker (Playwright):** Runs headless Chromium (`1920x1080`), handles role switching, fills dynamic forms, and captures PNG evidence.
   - **API Client (`httpx`):** Queries `ServiceReqTemplateParams`, fetches picklist values, verifies `Journal#Email` outgoing notifications, and cleans up `[AUTO-TEST]` records.
4. **Persistence (`artifacts/` & SQLite):** Stores run history, step telemetry, PNG proof screenshots, and output `.xlsx` reports.

## Supported Deployment Topologies (Unified Codebase)
| Setup | `RUNNER_MODE` | Dashboard Host | Playwright Host | Connectivity |
| :--- | :--- | :--- | :--- | :--- |
| **1. Local Workstation** | `local` | Local PC | Local PC | Local LAN/VPN to Ivanti |
| **2. Internal Server VM** | `local` | Internal Ubuntu/Win VM | Same Internal VM | Direct internal LAN to Ivanti |
| **3. Cloud + On-Prem Agent** | `server` + `agent` | Cloud Ubuntu Server | Customer LAN Machine | Outbound HTTPS (443) poll from agent to cloud |
| **4. Cloud + VPN/Tunnel** | `local` | Cloud Ubuntu Server | Cloud Ubuntu Server | Site-to-Site VPN / Tailscale / WireGuard |
| **5. Air-Gapped Bundle** | `local` | Customer Offline Host | Same Offline Host | Zero internet (`docker save` `.tar` archive) |

## Real-Time Telemetry & Polling Schemas

### WebSocket Event Payload (`/ws/logs/{run_id}`)
```json
{
  "run_id": "run_20261205_225000",
  "timestamp": "2026-12-05T22:50:12Z",
  "sheet": "Incident (ServiceDesk)",
  "step_no": 3,
  "process_step": "Creating an Incident Using a Blank Form",
  "status": "PASSED",
  "duration_ms": 1840,
  "message": "Incident #10492 created; Journal#Email verified.",
  "screenshot_url": "/artifacts/screenshots/run_20261205_225000/step_03_pass.png"
}
```
*Allowed `status` values:* `RUNNING`, `PASSED`, `FAILED`, `SCHEMA_DRIFT`, `INFO`.

### Remote Agent Polling Flow (`RUNNER_MODE=agent`)
1. `POST /api/agent/poll` (Header: `X-Agent-Token`) -> Returns next `PENDING` job payload or `204 No Content`.
2. Agent executes Playwright locally against on-premise Ivanti using local `.env` credentials.
3. `POST /api/agent/events` -> Streams step JSON events to cloud server, which relays them to `/ws/logs/{run_id}`.
4. `POST /api/agent/upload-screenshot` -> Multipart upload of PNG proof files to cloud `artifacts/screenshots/{run_id}/`.
