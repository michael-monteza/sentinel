# Project Sentinel (`itsm-sentinel`)

Automated UAT runner for **Ivanti Neurons for ITSM** (HEAT on-prem and Ivanti Cloud).

Upload a UAT `.xlsx` workbook, point Sentinel at an Ivanti URL, and it:

* drives the Ivanti UI with headless Chromium (Playwright), with a fresh browser context per run
  (1920×1080) and a time limit per step;
* fills Service Request forms dynamically, discovering the visible fields at runtime and applying
  `config/sr_overrides.json` first;
* optionally verifies tickets and outgoing notifications through the Ivanti REST API;
* captures a **full-page PNG proof** of every step, passed or failed, plus a text/HTML page capture
  for failed steps;
* streams live results to a web dashboard over WebSockets;
* exports the workbook back as a populated `.xlsx` UAT report with embedded proof thumbnails;
* keeps a run history (SQLite) with a page to browse, delete and clean up old runs.

It changes only records it created itself: every record it creates is titled
`[AUTO-TEST] Sentinel <run_id> …`, and edit steps refuse to touch any other ticket.

---

## Contents

1. [How it works](#1-how-it-works)
2. [Requirements](#2-requirements)
3. [Installation](#3-installation)
4. [Configuration (`.env`)](#4-configuration-env)
5. [Usage](#5-usage)
6. [Onboarding a new customer](#6-onboarding-a-new-customer-url--uat-workbook)
7. [Deployment setups](#7-deployment-setups)
8. [Air-gapped deployment](#8-air-gapped-deployment-tar)
9. [REST API and WebSocket reference](#9-rest-api-and-websocket-reference)
10. [Project structure](#10-project-structure)
11. [Development and tests](#11-development-and-tests)
12. [Security and operations](#12-security--operations)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. How it works

```
 Browser ──► Dashboard (app/web)  ──REST──►  FastAPI (app/api) ──► Orchestrator (app/core)
     ▲                                                                     │
     └──────────── WebSocket live log (/ws/logs/{run_id}) ◄───── events ───┤
                                                                           ▼
                        Runners (app/runners): Playwright UI + Ivanti REST client
                                                                           │
                        artifacts/: SQLite history, screenshots, reports ◄─┘
```

* **Workbook parsing.** Every test sheet is detected. Column headers are fuzzy-matched (No./Step,
  Business Process Step/Scenario, Steps, Expected Output, Status, Tested By, Start/End Date), and
  summary, cover and instruction tabs are skipped.
* **Step mapping.** Each row's wording is mapped to an action: log in, open a workspace, create a
  record, assign, change status, add a task, link an asset, and so on. Customer-specific wording can
  be remapped with `config/scenarios/*.json`.
* **Execution.** One run per target URL at a time. A run uses one browser context; each step gets a
  time limit and a proof screenshot.
* **Report.** The original workbook is filled in (status, tester, dates, remarks) and a proof
  thumbnail is embedded per step.

`RUNNER_MODE` selects the role of the process:

| `RUNNER_MODE` | Process | What it does |
| --- | --- | --- |
| `local`  | dashboard (uvicorn :8000) | UI + API + runs Playwright on the same host |
| `server` | dashboard (uvicorn :8000) | UI + API; queues runs for remote agents |
| `agent`  | `python -m app.agent`     | polls a `server` over outbound HTTPS and runs Playwright inside the customer LAN |

---

## 2. Requirements

| | Developer workstation | Docker host | Native Ubuntu server |
| --- | --- | --- | --- |
| OS | Windows 10/11, macOS, Linux | any with Docker Engine 24+ and Compose v2 | Ubuntu 24.04 LTS |
| Python | **3.12** | (in the image) | 3.12 (installed by the script) |
| Browser | Playwright Chromium (`playwright install chromium`) | (in the image) | installed by the script |
| Disk | ~1 GB (venv + Chromium) plus run artifacts | ~2 GB image | ~1.5 GB |
| Network | HTTP(S) access to the Ivanti URL | same | same |

Each screenshot is roughly 0.2–1 MB, so a 10-step run uses a few MB. The **Run history** page shows
disk usage and can clean up old runs.

---

## 3. Installation

### 3.1 Get the code

```bash
git clone https://github.com/michael-monteza/sentinel.git
cd sentinel
```

### 3.2 Developer workstation: Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
Copy-Item .env.example .env          # then edit .env (see section 4)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open <http://localhost:8000/>.

### 3.3 Developer workstation: Linux / macOS

```bash
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install --with-deps chromium   # --with-deps needs sudo on Linux
cp .env.example .env                                           # then edit .env (see section 4)
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 3.4 Docker (recommended for servers)

```bash
cp .env.example .env            # set RUNNER_MODE etc. (see section 4)
docker compose up -d --build    # http://<host>:8000/
docker compose logs -f
```

* The first start seeds the defaults (profiles, SR overrides, preset workbook) into empty `./config`
  and `./artifacts/templates` folders.
* The container runs as uid 1000. If the volumes aren't writable, run
  `sudo chown -R 1000:1000 artifacts config`.
* `shm_size: 1gb` is set in `docker-compose.yml`; Chromium crashes without it.

### 3.5 Native Ubuntu server (no Docker)

```bash
sudo ./deploy/install_ubuntu.sh                 # options: --mode local|server|agent, --port, --dir, --user
sudo systemctl status itsm-sentinel
sudo journalctl -u itsm-sentinel -f
```

The installer is idempotent; re-run it to upgrade. It installs:

* **Code:** `/opt/itsm-sentinel`, with a virtualenv.
* **Browser:** Chromium plus its OS libraries.
* **Dashboard styling:** Tailwind, bundled for offline use (`app/web/vendor/tailwind.js`).
* **Settings:** `/opt/itsm-sentinel/.env` (mode `0640`).
* **Service:** the systemd unit `itsm-sentinel.service`, running as the `sentinel` user.

It needs Ubuntu 24.04 (Python 3.12). On 22.04, add Python 3.12 first, or use Docker.

### 3.6 Check the installation

```bash
curl http://localhost:8000/api/health        # {"status":"ok","runner_mode":"local",...}
pytest tests/                                 # full test suite, see section 11
```

---

## 4. Configuration (`.env`)

Copy `.env.example` to `.env`. **Secrets live only in `.env`** or are typed into the dashboard per
run. They're never stored in code, profiles, SQLite or reports. `.env` is ignored by git; never
commit it.

| Variable | Default | Purpose |
| --- | --- | --- |
| `RUNNER_MODE` | `local` | `local`, `server` or `agent` |
| `SERVER_HOST` / `SERVER_PORT` | `0.0.0.0` / `8000` | dashboard bind address |
| `IVANTI_BASE_URL` | (example URL) | default target shown in the dashboard |
| `SENTINEL_PROFILE` | `default_ivanti` | default client profile (`config/profiles/<name>.json`) |
| `ARTIFACTS_DIR`, `SQLITE_PATH` | `artifacts`, `artifacts/sentinel.db` | outputs and run history |
| `UAT_TEMPLATE_PATH` | `artifacts/templates/…xlsx` | preset workbook offered in the dashboard |
| `PLAYWRIGHT_HEADLESS` | `true` | set `false` to watch the browser while developing |
| `STEP_TIMEOUT_SECONDS` | `20` | time limit per step. **Slow servers need 60** (a profile's `execution.step_timeout_seconds` overrides it) |
| `VIEWPORT_WIDTH` / `VIEWPORT_HEIGHT` | `1920` / `1080` | browser size |
| `AGENT_TOKEN` | (empty) | shared secret for `X-Agent-Token`. Required in `server` and `agent` mode |
| `AGENT_SERVER_URL`, `AGENT_POLL_INTERVAL_SECONDS` | (empty), `5` | agent mode only |
| `AGENT_ALLOW_INSECURE` | `false` | allow a plain-`http` server URL outside localhost (lab use only) |
| `IVANTI_USERNAME`, `IVANTI_PASSWORD`, `IVANTI_ROLE`, `IVANTI_API_KEY`, `IVANTI_AUTH_MODE`, `IVANTI_TENANT` | (empty) | fallback credentials, used when none are typed in the dashboard |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | reverse-proxy IPs trusted for `X-Forwarded-*` |
| `MAX_UPLOAD_MB` | `25` | workbook upload limit |

Restart the server after changing `.env`.

---

## 5. Usage

### 5.1 Start the server

| Mode | Command |
| --- | --- |
| `local` / `server` | `uvicorn app.main:app --host 0.0.0.0 --port 8000` (add `--reload` while developing) |
| `agent` | `RUNNER_MODE=agent python -m app.agent` (PowerShell: `$env:RUNNER_MODE="agent"; python -m app.agent`) |
| Docker | `docker compose up -d` (agent: `docker compose --profile agent up -d sentinel-agent`) |

### 5.2 Run a UAT test from the dashboard

Open `http://<host>:8000/`.

1. **Target.**
   * Pick a **Client profile**, or type the **Target Ivanti URL**. Any form works:
     `…/HEAT/Default.aspx#123`, the HEAT root, or a cloud tenant URL.
   * Enter the **Username** and **Password** of a UAT test account, and the **Default role**
     (for example `Administrator` or `Service Desk Analyst`).
   * Optional: **API key**, **REST auth** mode and **Tenant**, for the REST checks. Without them,
     the run is UI-only.
   * Optional: untick **Headless** to watch the browser (local mode).
   * **Save profile** stores the URL and settings, never the password or key.
2. **Workbook.** Drop a UAT `.xlsx` onto the drop zone, or pick a preset. The detected sheets appear
   with their step counts.
3. **Test sheets.** Tick the sheets to run (**All** / **None**).
4. **Run.**
   * Leave **Auto cleanup** on to delete the `[AUTO-TEST]` records that the run created, through the
     REST API, when it finishes.
   * Click **Start Test Run**. A second run against the same URL is refused until the first one
     finishes.
   * **Abort Run** stops it.
5. **Watch.**
   * The KPI cards show passed, failed, pending and pass rate.
   * **Schema drift alerts** appear when a Service Request form's fields changed.
   * The live log lists every step with its message. Click **Proof** to open the screenshot in a
     lightbox.
6. **Report.** When the run finishes, click **Download UAT Report (.xlsx)**. It's the original
   workbook with Status, Tested By, dates, remarks and an embedded proof thumbnail per step.

Tips for a first run on a new instance:

* Start with one sheet.
* Open the proof of every FAILED step. Each one also has a `_page.txt` capture (frames, ARIA
  snapshot, visible text) next to the PNG in `artifacts/screenshots/<run_id>/`.
* If steps time out on a slow server, raise the step timeout to 60 s in the profile or `.env`.

### 5.3 Run history

Open **Run history** (top navigation, or `http://<host>:8000/history`).

* **Browse.** Every run, with status, totals, target, disk usage and screenshot count. Filter by text
  and status.
* **Open.** Re-opens the run on the dashboard (`/?run=<run_id>`), with its full log and proofs.
* **Report.** Downloads the run's `.xlsx` report.
* **Delete.** Removes a finished run: its history rows, screenshots and report. Running runs can't be
  deleted. **Delete selected** does the same for every ticked run.
* **Clean up.** Builds a preview first; nothing is deleted until you confirm. Filters:
  * older than *N* days;
  * keep the last *N* runs;
  * by status;
  * all finished runs;
  * orphan files: screenshot folders and reports that no run refers to.

  The confirmed cleanup deletes only the items the preview listed.

### 5.4 Remote agent (cloud dashboard, Playwright inside the customer LAN)

See [setup 3](#7-deployment-setups). Briefly:

1. The server runs with `RUNNER_MODE=server` and an `AGENT_TOKEN`.
2. The agent runs with `RUNNER_MODE=agent`, `AGENT_SERVER_URL=https://…` and the same token.
3. Runs started on the dashboard are queued. The agent polls, runs them locally, and streams events
   and proofs back to the server.

### 5.5 Inspection tour (read-only, for new instances)

```bash
python -m app.inspect_tour <ivanti-url>
```

This opens a visible browser. You sign in by hand, and it records page captures of the workspaces
into `artifacts/inspection/<timestamp>/`. It changes nothing on the instance. Use it to learn a new
tenant's layout before writing profile or scenario rules.

### 5.6 Outputs

| Path | Content |
| --- | --- |
| `artifacts/sentinel.db` | run history (SQLite): runs, step events, screenshot index |
| `artifacts/screenshots/<run_id>/` | `<sheet>_step_<n>_pass.png` / `_fail.png`, plus `_page.txt` / `_page.html.gz` for failures |
| `artifacts/reports/Sentinel_UAT_Results_<run_id>.xlsx` | exported UAT report |
| `artifacts/schema_snapshots/*.json` | last known field list per form, for SCHEMA_DRIFT detection |
| `artifacts/templates/*.xlsx` | preset workbooks offered in the dashboard |
| `artifacts/uploads/` | uploaded workbooks |

---

## 6. Onboarding a new customer (URL + UAT workbook)

There's nothing to change in Python.

1. **Workbook.** Drag the customer's `.xlsx` onto the dashboard and check the detected sheets and
   step counts. To make it a one-click preset, copy it into `artifacts/templates/` and restart.
2. **Profile.** Create `config/profiles/<customer>.json` (start from `default_ivanti.json`), or type
   the URL in the dashboard and use **Save profile**. Useful keys:
   * `base_url`: any URL form.
   * `roles`: logical role → the tenant's role label, e.g. `"service_desk": "Service Desk Analyst"`.
   * `sheet_runners`: sheet title → `{runner, role}` when titles don't make the role obvious.
   * `excel.header_aliases` / `excel.summary_aliases` / `excel.skip_sheet_keywords`: for unusual
     workbooks.
   * `execution.step_timeout_seconds`: per-step limit (60 for slow servers).
   * `execution.auto_cleanup` and `execution.cleanup_targets`: `[{collection, marker_field}]`. These
     delete only records titled with *that run's* `[AUTO-TEST] Sentinel <run_id>` prefix.

   Never put passwords or keys in a profile; the API strips them anyway.
3. **Service Request fields.** Add offering-specific values to `config/sr_overrides.json`
   (`default.fields`, `offerings.<name>.fields`, `generators`, `skip_fields`). Any other mandatory
   field is filled automatically by type. Form changes raise **SCHEMA_DRIFT** alerts, compared
   against `artifacts/schema_snapshots/`.
4. **Custom flows.** Drop `config/scenarios/*.json` files:
   * `rules` (regex → action) remap step wording;
   * `sheet` + `steps` override specific rows;
   * standalone scenarios cover customer-specific journeys.
5. **Dry run.** Run one sheet with a UAT test account and review the screenshots. Then run everything
   and download the report.

---

## 7. Deployment setups

| # | Setup | Mode(s) | Dashboard + Playwright run on | Network path to Ivanti |
| --- | --- | --- | --- | --- |
| 1 | Local workstation | `local` | your PC | LAN / VPN |
| 2 | Internal server VM | `local` | an internal Ubuntu/Windows VM | direct LAN |
| 3 | Cloud + on-prem agent | `server` + `agent` | dashboard: cloud. Playwright: customer LAN | agent → cloud: outbound HTTPS 443 only |
| 4 | Cloud + VPN/tunnel | `local` | cloud server | site-to-site VPN / Tailscale / WireGuard |
| 5 | Air-gapped bundle | `local` | customer offline host | none (`docker save` `.tar`) |

**1. Local workstation.** Follow section 3.2 or 3.3, or run `docker compose up -d`. Open
`http://localhost:8000/`.

**2. Internal server VM.** Run `sudo ./deploy/install_ubuntu.sh --mode local`, or Docker with
`RUNNER_MODE=local`. Users reach the dashboard on `http://<vm>:8000/`. Restrict access to the
analysts' subnet (section 12).

**3. Cloud server + on-prem agent.** No inbound firewall rule is needed at the customer.

* **Cloud side:**
  1. Run `sudo ./deploy/install_ubuntu.sh --mode server`. It generates `AGENT_TOKEN` in `.env`.
  2. Put the server behind HTTPS (section 12).
* **Customer LAN side**, either natively:
  ```bash
  sudo ./deploy/install_ubuntu.sh --mode agent \
       --server-url https://sentinel.example.com --agent-token '<AGENT_TOKEN from the server>'
  ```
  or with Docker: set `AGENT_SERVER_URL` and `AGENT_TOKEN` in `.env`, then run
  `docker compose --profile agent up -d sentinel-agent`.
* **How a run flows:**
  1. The agent polls `POST /api/agent/poll`.
  2. It downloads the workbook and runs Playwright locally.
  3. It streams events and PNG proofs back to the server.
  4. The server builds the report.
* **Credentials:** those typed in the dashboard are handed to the agent in memory only. If none are
  typed, the agent uses `IVANTI_USERNAME` / `IVANTI_PASSWORD` / `IVANTI_API_KEY` from its own `.env`.
* **HTTPS:** the agent refuses plain `http://` server URLs except on localhost.
  `AGENT_ALLOW_INSECURE=true` overrides this for lab use only.
* **Windows EPM steps:** run an agent on a Windows host to execute these. On Linux they're logged as
  `INFO` (not automatable).

**4. Cloud + VPN/tunnel.** Same as setup 2, on a cloud VM whose routing reaches the Ivanti URL
through the tunnel. To check, run `curl -k <ivanti-url>/HEAT/` from the VM before starting.

**5. Air-gapped bundle.** See section 8.

---

## 8. Air-gapped deployment (`.tar`)

On a machine **with** internet and Docker:

```bash
docker compose build                                  # or: docker build -t itsm-sentinel:latest .
docker save -o itsm-sentinel.tar itsm-sentinel:latest
sha256sum itsm-sentinel.tar > itsm-sentinel.tar.sha256
```

The image already contains Python, Chromium plus its OS libraries, bundled Tailwind, the default
config and the preset workbook. Nothing is downloaded at runtime.

Copy `itsm-sentinel.tar`, its `.sha256`, `docker-compose.yml` and `.env.example` to the offline
host, then run:

```bash
sha256sum -c itsm-sentinel.tar.sha256
docker load -i itsm-sentinel.tar
cp .env.example .env                                  # RUNNER_MODE=local
mkdir -p artifacts config && sudo chown -R 1000:1000 artifacts config
docker compose up -d --no-build
```

To upgrade, load the new `.tar` and run `docker compose up -d --no-build`. Volumes (history,
reports, config) are kept.

**Native air-gapped install (no Docker).** This works when the target already has Python 3.12 and
Chromium's OS libraries, for example from an internal apt mirror.

1. On an online host running the same Ubuntu release and architecture:
   ```bash
   ./deploy/build_offline_bundle.sh ./bundle
   ```
   This collects the wheels, Chromium, Tailwind, the OS package list and any .debs it can download.
2. Copy the source tree and `./bundle` across, then:
   ```bash
   sudo ./deploy/install_ubuntu.sh --offline ./bundle
   ```

---

## 9. REST API and WebSocket reference

Interactive docs: `http://<host>:8000/docs` (OpenAPI).

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | health and runner mode |
| POST | `/api/templates/upload` | upload a UAT workbook (multipart); returns `template_id` and detected sheets |
| GET | `/api/templates`, `/api/templates/{id}` | list workbooks / sheets and step counts |
| GET / POST | `/api/profiles`, `/api/profiles/{id}` | list, read, save client profiles (secrets stripped) |
| GET | `/api/scenarios` | loaded scenario files |
| POST | `/api/runs/start` | start a run (target, template, sheets, credentials); `202` with `run_id` |
| POST | `/api/runs/{id}/stop` | abort a run |
| GET | `/api/runs`, `/api/runs/{id}` | runs and their totals |
| GET | `/api/runs/{id}/events` | step events (`?after_seq=`, `?status=`) |
| GET | `/api/runs/{id}/export` | download the `.xlsx` report |
| GET | `/api/history` | runs with disk usage, screenshot count and `deletable` |
| DELETE | `/api/runs/{id}` | delete a finished run and its files (`409` while it's active) |
| POST | `/api/runs/cleanup` | bulk cleanup; `dry_run` defaults to `true` (preview) |
| WS | `/ws/logs/{run_id}` | live step events |
| POST | `/api/agent/poll`, `/events`, `/upload-screenshot`, `/complete`; GET `/api/agent/runs/{id}/template` | agent protocol (`X-Agent-Token`), server mode only |

Step event payload (WebSocket and `/events`):

```json
{
  "run_id": "run_20261207_093126_c588",
  "timestamp": "2026-12-07T01:31:40Z",
  "sheet": "Incident (Administrator)",
  "step_no": 3,
  "process_step": "Creating an Incident",
  "status": "PASSED",
  "duration_ms": 14210,
  "message": "incident created: #11205 [AUTO-TEST] Sentinel run_20261207_093126_c588 incident",
  "screenshot_url": "/artifacts/screenshots/run_20261207_093126_c588/incident_administrator_step_3_pass.png"
}
```

`status` is one of `RUNNING`, `PASSED`, `FAILED`, `SCHEMA_DRIFT`, `INFO`. More payload schemas are in
[`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## 10. Project structure

```
app/
  main.py              FastAPI app, static pages, router wiring
  agent.py             remote polling worker (RUNNER_MODE=agent)
  inspect_tour.py      read-only capture tour of a new instance
  api/                 REST routes, history routes, agent routes, WebSocket log streamer
  core/                settings, SQLite, orchestrator queue, run executor, run history,
                       Excel parser/writer/evidence, Ivanti REST client, profiles, templates
  runners/             Playwright base runner, HEAT form/lookup/search helpers, record actions,
                       incident / service request / ITAM runners, dynamic SR form filler,
                       scenario dispatcher, page capture
  web/                 index.html (dashboard), history.html (run history), vendor/tailwind.js
config/
  profiles/            client profiles (*.json, no secrets)
  scenarios/           optional step-wording rules and custom scenarios
  sr_overrides.json    Service Request field values
artifacts/             runtime outputs (ignored by git, see section 5.6)
deploy/                Ubuntu installer, systemd unit, Docker entrypoint, offline bundle builder
docs/                  ROADMAP.md (phases and acceptance criteria), getting-started.html
tests/                 pytest suite, fixtures, fake Ivanti server
Dockerfile, docker-compose.yml, requirements.txt, .env.example
```

---

## 11. Development and tests

```bash
pytest tests/                       # full suite (about 3 minutes)
pytest tests/test_heat_lookup.py -q # one file
pytest -k history                   # by name
```

* Browser tests (`@pytest.mark.browser`) use a local Playwright Chromium against HTML fixtures that
  copy real HEAT markup. They're skipped when Chromium isn't installed.
* API and orchestrator tests run against an in-process fake Ivanti (`tests/_fake_ivanti.py`).
  **No test touches a real Ivanti instance.**

House rules (see `CLAUDE.md` and `.claude/rules/`):

* **No hardcoded ExtJS IDs.** Ivanti generates dynamic `ext-gen…` IDs. Locate elements by visible
  text, `aria-label`, `data-qtip`, role, or stable HEAT attributes (`frsqa_fname`, `x-frs-id-…`).
* **Dynamic Service Request forms.** Never hardcode offering parameters. Discover the visible fields
  at runtime and apply `config/sr_overrides.json` first.
* **Browser isolation.** A fresh `BrowserContext` (1920×1080, `ignore_https_errors=True`) per run,
  and a time limit per step.
* **Proof capture.** A full-page PNG on every PASSED and FAILED step, embedded in the report.
* **Modularity.** Python files stay under 250 lines.
* **No secrets** in code, profiles, docs or commits; they come from `.env` or the run's session
  payload.
* **Only touch the run's own records.** Edit steps act only on records the same run created.

---

## 12. Security & operations

* **Dashboard access.** The dashboard and REST API have **no login** of their own. Keep them on a
  trusted network, or put them behind a reverse proxy that adds authentication and TLS. Only the
  agent routes are token-protected.
* **WebSockets through a reverse proxy.** The live log at `/ws/logs/{run_id}` needs the WebSocket
  upgrade headers. An nginx example:
  ```nginx
  location / {
      proxy_pass http://127.0.0.1:8000;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_set_header Host $host;
      proxy_set_header X-Forwarded-Proto $scheme;
      proxy_read_timeout 3600s;
      client_max_body_size 30m;
  }
  ```
* **What is served.** Only `/artifacts/screenshots/*` is served directly. Reports are downloaded
  through `/api/runs/{id}/export`. The SQLite database and uploaded workbooks are never served.
* **Screenshots contain ticket data.** Treat `artifacts/` as confidential and clean it up from the
  Run history page.
* **Concurrency.** Runs against different target URLs execute in parallel. A second run against the
  same URL is refused (HTTP 409) until the first finishes or is aborted.
* **Backup.** Back up `artifacts/` (SQLite history, reports, screenshots, snapshots) and `config/`.
* **Health check.** `GET /api/health` returns `{"status":"ok","runner_mode":...}`.
* **After a restart.** Runs interrupted by a restart are marked `FAILED`. Queued remote runs stay
  queued.

---

## 13. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Executable doesn't exist ... chromium-XXXX` | Playwright and browser versions differ. Run `python -m playwright install chromium`, or rebuild the image |
| Chromium crashes in Docker | keep `shm_size: 1gb` (already in compose) |
| `Permission denied` on `artifacts/` in Docker | `sudo chown -R 1000:1000 artifacts config` |
| Steps fail with `step timed out after 20s` | the server is slow; set `STEP_TIMEOUT_SECONDS=60` in `.env` or `execution.step_timeout_seconds` in the profile |
| `Page.goto: net::ERR_CONNECTION_TIMED_OUT` | the Ivanti host is unreachable from this machine; check the VPN / network, then re-run |
| Login refused; later steps say `not retried` | wrong account, password or role. Sentinel stops retrying after the server refuses a login |
| Edit steps say `no record created by this run` | the create step failed. Sentinel never edits a ticket it didn't create; fix the create step first |
| Every step fails at login | check the URL, account and role label (profile `roles`). Open a FAILED step's proof screenshot |
| Agent: `AGENT_SERVER_URL must use https` | use the HTTPS URL of the server. For lab use only, set `AGENT_ALLOW_INSECURE=true` |
| Agent routes return 404 | the server needs `RUNNER_MODE=server` **and** a non-empty `AGENT_TOKEN` |
| Dashboard unstyled offline | `app/web/vendor/tailwind.js` is missing. Rebuild the image, or copy it from an offline bundle |
| Disk filling up | **Run history** → **Clean up** (preview first), or delete single runs |

Architecture and payload schemas: [`ARCHITECTURE.md`](ARCHITECTURE.md). Build history and acceptance
criteria: [`docs/ROADMAP.md`](docs/ROADMAP.md).
