"""Remote polling agent (RUNNER_MODE=agent): ``python -m app.agent``.

Runs inside the customer LAN and only makes OUTBOUND HTTPS calls to the central server:
poll for a job -> download its UAT workbook -> run Playwright locally against the target
Ivanti URL (credentials from the job hand-off or the agent's own .env) -> stream step events
and PNG proofs -> report results. A server-side stop is honoured on the next event post.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import unquote, urlsplit

import httpx

from app.core.excel_models import StepResult
from app.core.run_executor import Executor, execute_job
from app.core.run_models import RunCredentials, RunJob
from app.core.settings import Settings

log = logging.getLogger("sentinel.agent")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}


def env_credentials() -> RunCredentials:
    """The agent's own Ivanti credentials from its local .env (used when the job carries none)."""
    return RunCredentials(
        username=os.getenv("IVANTI_USERNAME", ""), password=os.getenv("IVANTI_PASSWORD", ""),
        role=os.getenv("IVANTI_ROLE", ""), tenant=os.getenv("IVANTI_TENANT", ""),
        api_key=os.getenv("IVANTI_API_KEY", ""), auth_mode=os.getenv("IVANTI_AUTH_MODE") or None)


class Agent:
    def __init__(self, settings: Settings, *, transport: Optional[httpx.AsyncBaseTransport] = None,
                 executor: Executor = execute_job, agent_id: Optional[str] = None,
                 credentials: Optional[RunCredentials] = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        url = settings.agent_server_url
        parts = urlsplit(url)
        if not url or parts.scheme not in ("http", "https"):
            raise ValueError("AGENT_SERVER_URL must be an http(s) URL")
        if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS and not settings.agent_allow_insecure:
            raise ValueError("AGENT_SERVER_URL must use https (set AGENT_ALLOW_INSECURE=true to override)")
        if not settings.agent_token:
            raise ValueError("AGENT_TOKEN is required in agent mode")
        self.settings = settings
        self.executor = executor
        self.sleep = sleep
        self.agent_id = agent_id or socket.gethostname()[:64] or "agent"
        self.credentials = credentials
        self.http = httpx.AsyncClient(base_url=url, transport=transport, timeout=60.0, headers={
            "X-Agent-Token": settings.agent_token, "X-Agent-Id": self.agent_id})

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _post(self, path: str, attempts: int = 3, **kw: Any) -> httpx.Response:
        for i in range(attempts):
            try:
                r = await self.http.post(path, **kw)
                if r.status_code < 500 or i == attempts - 1:
                    return r
            except httpx.TransportError:
                if i == attempts - 1:
                    raise
            await self.sleep(min(2 ** i, 10))
        raise RuntimeError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------ polling loop
    async def poll(self) -> Optional[dict]:
        r = await self._post("/api/agent/poll")
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return r.json()

    async def run_once(self) -> Optional[str]:
        """Poll once; execute the job if there is one. Returns the run id or None."""
        job = await self.poll()
        if job is None:
            return None
        await self.execute(job)
        return job["run_id"]

    async def run_forever(self, stop: Optional[asyncio.Event] = None) -> None:
        log.info("agent %s polling %s every %.0fs", self.agent_id, self.settings.agent_server_url,
                 self.settings.agent_poll_interval_s)
        failures = 0
        while stop is None or not stop.is_set():
            try:
                ran = await self.run_once()
                failures = 0
                if ran is None:
                    await self.sleep(self.settings.agent_poll_interval_s)
            except (httpx.HTTPError, OSError) as e:
                failures += 1
                wait = min(self.settings.agent_poll_interval_s * 2 ** failures, 300)
                log.warning("poll failed (%s); retrying in %.0fs", type(e).__name__, wait)
                await self.sleep(wait)

    # ------------------------------------------------------------ one job
    async def _download_template(self, payload: dict) -> Path:
        r = await self.http.get(payload["template_url"])
        r.raise_for_status()
        path = self.settings.uploads_dir / "agent" / f"{payload['run_id']}.xlsx"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
        return path

    def _job(self, payload: dict, template: Path) -> RunJob:
        sent = RunCredentials(**payload["credentials"]) if payload.get("credentials") else None
        creds = sent if sent is not None and sent.has_ui_login else (self.credentials or env_credentials())
        return RunJob(
            run_id=payload["run_id"], target_url=payload["target_url"], template_path=template,
            sheets=payload.get("sheets") or [], scenarios=payload.get("scenarios") or [],
            profile=payload.get("profile") or {}, credentials=creds,
            auto_cleanup=bool(payload.get("auto_cleanup")),
            headless=bool(payload.get("headless", True)) and self.settings.headless,
            step_timeout_s=float(payload.get("step_timeout_s") or self.settings.step_timeout_s),
            screenshots_root=self.settings.screenshots_dir, snapshots_dir=self.settings.snapshots_dir,
            scenarios_dir=self.settings.scenarios_dir)

    async def _upload(self, run_id: str, path: Path) -> Optional[str]:
        if not path.is_file():
            return None
        r = await self._post("/api/agent/upload-screenshot", data={"run_id": run_id},
                             files={"file": (path.name, path.read_bytes(), "image/png")})
        return r.json().get("screenshot_url") if r.status_code == 201 else None

    async def execute(self, payload: dict) -> str:
        run_id = payload["run_id"]
        results: list[StepResult] = []
        uploaded: dict[str, str] = {}   # local file name -> server URL
        status, error, aborted = "COMPLETED", None, False
        template = await self._download_template(payload)
        job = self._job(payload, template)
        task: Optional[asyncio.Task] = None

        async def sink(event: dict) -> None:
            nonlocal aborted
            event = {**event, "run_id": run_id}
            url = event.get("screenshot_url")
            if url:
                name = Path(unquote(url.replace("\\", "/").rsplit("/", 1)[-1])).name
                if name not in uploaded:
                    uploaded[name] = await self._upload(run_id, job.screenshots_root / run_id / name) or url
                event["screenshot_url"] = uploaded[name]
            r = await self._post("/api/agent/events", json={"run_id": run_id, "events": [event]})
            if r.status_code == 200 and r.json().get("abort") and not aborted:
                aborted = True
                log.warning("run %s stopped by the server - aborting", run_id)
                if task is not None:
                    task.cancel()

        task = asyncio.create_task(self.executor(job, sink, results))
        try:
            await task
        except asyncio.CancelledError:
            if not aborted:
                raise
            status, error = "ABORTED", "aborted by server"
        except Exception as e:  # noqa: BLE001 - report the failure to the server
            log.exception("run %s failed", run_id)
            status, error = "FAILED", f"{type(e).__name__}: {e}"
        await self._complete(run_id, status, error, results, uploaded)
        return status

    async def _complete(self, run_id: str, status: str, error: Optional[str],
                        results: list[StepResult], uploaded: dict[str, str]) -> None:
        body = {"run_id": run_id, "status": status, "error": error, "results": [{
            "sheet": r.sheet, "step_no": r.step_no, "status": r.status, "message": r.message,
            "tested_by": r.tested_by,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "screenshot_url": uploaded.get(r.screenshot_path.name) if r.screenshot_path else None,
        } for r in results]}
        r = await self._post("/api/agent/complete", json=body)
        if r.status_code not in (200, 409):   # 409: server already closed the run (stopped)
            log.error("complete for %s rejected: HTTP %s", run_id, r.status_code)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    if settings.runner_mode != "agent":
        log.warning("RUNNER_MODE is %r; starting the polling agent anyway", settings.runner_mode)
    settings.ensure_dirs()
    agent = Agent(settings)

    async def run() -> None:
        try:
            await agent.run_forever()
        finally:
            await agent.aclose()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log.info("agent stopped")


if __name__ == "__main__":
    main()
