"""Run orchestrator: per-target-URL locking, local execution tasks, server-mode job queue.

* ``local``  - each run executes in-process as an asyncio task (own Playwright browser).
* ``server`` - runs are queued as PENDING and handed to polling agents (see ``agent_hub``).
Parallel runs against *different* target URLs are allowed; a second run against the same URL
is refused with ``RunConflict`` until the first one finishes. Credentials live in memory only.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, unquote

from app.core.database import Database, now_iso
from app.core.event_bus import EventBus
from app.core.excel_handler import export_report, new_run_id, parse_workbook
from app.core.excel_models import StepResult
from app.core.profiles import ProfileStore
from app.core.run_executor import Executor, excel_options, execute_job, select_sheets
from app.core.run_models import ACTIVE_STATUSES, TERMINAL_STATUSES, RunJob, RunRequest, target_key
from app.core.settings import PROJECT_ROOT, Settings
from app.runners.runner_models import make_event
from app.runners.scenario_dispatcher import load_scenarios

log = logging.getLogger(__name__)


class RunConflict(Exception):
    def __init__(self, target_url: str, active_run_id: str):
        super().__init__(f"a run is already active for {target_url}: {active_run_id}")
        self.active_run_id = active_run_id


class Orchestrator:
    def __init__(self, db: Database, bus: EventBus, settings: Settings, profiles: ProfileStore,
                 executor: Executor = execute_job):
        self.db, self.bus, self.settings, self.profiles = db, bus, settings, profiles
        self.executor = executor
        self.mode = "server" if settings.runner_mode == "server" else "local"
        self._active: dict[str, str] = {}          # target_key -> run_id
        self._tasks: dict[str, asyncio.Task] = {}  # local runs
        self._secrets: dict[str, Any] = {}         # run_id -> RunCredentials (server mode, memory only)
        self._finishing: set[str] = set()          # finish() runs once per run (Stop vs normal end)
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ start
    async def resolve(self, req: RunRequest) -> tuple[str, Path, dict, Optional[str]]:
        profile = await self.profiles.get(req.profile_id) or {}
        if req.profile_id and not profile:
            raise ValueError(f"unknown profile: {req.profile_id}")
        target = req.target_url or profile.get("base_url")
        if not target:
            raise ValueError("target_url is required (or a profile with base_url)")
        if req.template_id:
            tpl = await self.db.get_template(req.template_id)
            if tpl is None:
                raise ValueError(f"unknown template: {req.template_id}")
            path = Path(tpl["path"])
        elif profile.get("uat_template"):
            path = Path(profile["uat_template"])
            path = path if path.is_absolute() else PROJECT_ROOT / path
        else:
            raise ValueError("template_id is required (or a profile with uat_template)")
        if not path.is_file():
            raise ValueError(f"template file missing: {path.name}")
        return target, path, profile, req.template_id

    async def _validate(self, req: RunRequest, path: Path, profile: dict) -> int:
        """Raises ValueError on unknown sheets/scenarios; returns the planned step count."""
        parsed = await asyncio.to_thread(parse_workbook, path, **excel_options(profile))
        sheets = select_sheets(parsed, req.sheets)
        known = {s.name: s for s in load_scenarios(self.settings.scenarios_dir)}
        unknown = [s for s in req.scenarios if s not in known]
        if unknown:
            raise ValueError(f"unknown scenarios: {unknown}")
        return sum(len(s.steps) for s in sheets) + sum(len(known[n].steps) for n in req.scenarios)

    async def start_run(self, req: RunRequest) -> dict:
        target, path, profile, template_id = await self.resolve(req)
        if self.mode == "local" and not req.credentials.has_ui_login:
            raise ValueError("credentials.username and credentials.password are required")
        planned = await self._validate(req, path, profile)
        auto_cleanup = req.auto_cleanup if req.auto_cleanup is not None else \
            bool((profile.get("execution") or {}).get("auto_cleanup", False))
        key = target_key(target)
        run_id = f"{new_run_id()}_{secrets.token_hex(2)}"
        stored = {**req.public_dict(), "target_url": target, "auto_cleanup": auto_cleanup,
                  "planned_steps": planned,
                  "profile": {k: v for k, v in profile.items() if k != "source"}}
        async with self._lock:
            if key in self._active:
                raise RunConflict(target, self._active[key])
            status = "PENDING" if self.mode == "server" else "RUNNING"
            await self.db.create_run(run_id, target, key, self.mode, status, template_id, path,
                                     req.profile_id, stored)
            self._active[key] = run_id
        if self.mode == "server":
            if req.credentials.has_ui_login or req.credentials.api_key.get_secret_value():
                self._secrets[run_id] = req.credentials   # else the agent uses its own .env
            await self.emit(run_id, make_event(run_id, None, "INFO", "Queued for a remote agent"))
        else:
            await self.db.update_run(run_id, started_at=now_iso())
            job = self.job_from_run(await self.db.get_run(run_id) or {}, req.credentials)
            self._tasks[run_id] = asyncio.create_task(self._run_local(job), name=run_id)
        return await self.db.get_run(run_id) or {}

    def job_from_run(self, run: dict, credentials: Any) -> RunJob:
        request = run.get("request") or {}
        kw = {"credentials": credentials} if credentials is not None else {}
        return RunJob(run_id=run["id"], target_url=run["target_url"],
                      template_path=Path(run["template_path"]), sheets=request.get("sheets") or [],
                      scenarios=request.get("scenarios") or [], profile=request.get("profile") or {},
                      auto_cleanup=bool(request.get("auto_cleanup")),
                      headless=bool(request.get("headless", True)) and self.settings.headless,
                      step_timeout_s=self.settings.step_timeout_s,
                      screenshots_root=self.settings.screenshots_dir,
                      snapshots_dir=self.settings.snapshots_dir,
                      scenarios_dir=self.settings.scenarios_dir, **kw)

    async def _run_local(self, job: RunJob) -> None:
        results: list[StepResult] = []
        status, error = "COMPLETED", None

        async def sink(event: dict) -> None:
            await self.emit(job.run_id, event)
        try:
            await self.executor(job, sink, results)
        except asyncio.CancelledError:
            status, error = "ABORTED", "aborted by user"
        except Exception as e:  # noqa: BLE001 - a run failure must not crash the server
            log.exception("run %s failed", job.run_id)
            status, error = "FAILED", f"{type(e).__name__}: {e}"
        finally:
            self._tasks.pop(job.run_id, None)
        await self.finish(job.run_id, results, status, error)

    # ------------------------------------------------------------ events
    def public_screenshot(self, run_id: str, url: Optional[str]) -> Optional[str]:
        """Rewrite runner URLs (file:// or project-relative) to the served /artifacts path."""
        if not url:
            return url
        name = Path(unquote(url.replace("\\", "/").rsplit("/", 1)[-1])).name
        if name and (self.settings.screenshots_dir / run_id / name).is_file():
            return f"/artifacts/screenshots/{run_id}/{quote(name)}"
        return url

    async def emit(self, run_id: str, event: dict) -> dict:
        event = {**event, "run_id": run_id}
        event["screenshot_url"] = self.public_screenshot(run_id, event.get("screenshot_url"))
        if event.get("page_capture_url"):   # same run folder as the proof PNG
            event["page_capture_url"] = self.public_screenshot(run_id, event["page_capture_url"])
        event["seq"] = await self.db.add_event(run_id, event)
        self.bus.publish(run_id, event)
        return event

    # ------------------------------------------------------------ stop / finish
    async def stop_run(self, run_id: str) -> dict:
        run = await self.db.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run["status"] in TERMINAL_STATUSES:
            return run
        task = self._tasks.get(run_id)
        if task is not None:
            task.cancel()
            await asyncio.wait([task], timeout=60)
        elif run["mode"] == "local":   # its task already ended and is finishing: let it finish
            return await self.db.get_run(run_id) or run
        else:   # queued or running on a remote agent: the agent learns on its next event post
            await self.finish(run_id, [], "ABORTED", "aborted by user")
        return await self.db.get_run(run_id) or run

    async def finish(self, run_id: str, results: list[StepResult], status: str,
                     error: Optional[str]) -> None:
        if run_id in self._finishing:   # run_20261206_212728: Stop and the normal end both finished
            return                      # it, logging ABORTED and then COMPLETED
        self._finishing.add(run_id)     # claimed before any await: no second finish can slip in
        run = await self.db.get_run(run_id)
        if run is None or run["status"] in TERMINAL_STATUSES:
            return
        self._secrets.pop(run_id, None)
        totals: dict[str, Any] = {"steps": len(results)}
        for r in results:
            totals[r.status.lower()] = totals.get(r.status.lower(), 0) + 1
        report = None
        if results:
            try:
                exported = await asyncio.to_thread(self._export, run, results)
                report = str(exported.output_path)
                totals["sheets"] = {k: v.model_dump() for k, v in exported.sheet_totals.items()}
            except Exception as e:  # noqa: BLE001 - keep the run record consistent
                log.exception("report export failed for %s", run_id)
                error = f"{error + '; ' if error else ''}report export failed: {type(e).__name__}"
        await self.db.update_run(run_id, status=status, finished_at=now_iso(), totals=totals,
                                 report_path=report, error=error)
        async with self._lock:
            if self._active.get(run["target_key"]) == run_id:
                self._active.pop(run["target_key"], None)
        msg = f"Run {status}: {totals.get('passed', 0)} passed, {totals.get('failed', 0)} failed"
        await self.emit(run_id, make_event(run_id, None, "INFO", msg + (f" ({error})" if error else ""),
                                           run_status=status, final=True))

    def _export(self, run: dict, results: list[StepResult]):
        profile = (run.get("request") or {}).get("profile") or {}
        opts = excel_options(profile)
        return export_report(run["template_path"], results, run["id"], self.settings.reports_dir,
                             extra_aliases=opts["extra_aliases"], skip_keywords=opts["skip_keywords"],
                             summary_aliases=(profile.get("excel") or {}).get("summary_aliases"))

    # ------------------------------------------------------------ lifecycle
    async def recover(self) -> None:
        """After a restart: orphaned local runs fail; remote runs keep their target lock."""
        for run in await self.db.runs_with_status(*ACTIVE_STATUSES):
            if run["mode"] == "local":
                await self.finish(run["id"], [], "FAILED", "server restarted during the run")
            else:
                self._active[run["target_key"]] = run["id"]

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=60)

    def pop_secret(self, run_id: str) -> Any:
        return self._secrets.pop(run_id, None)

    def is_active(self, run_id: str) -> bool:
        return run_id in self._active.values()
