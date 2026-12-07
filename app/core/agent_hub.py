"""Server side of the remote-agent protocol (RUNNER_MODE=server).

poll -> claim the oldest PENDING run; events -> relay to /ws/logs/{run_id} (answering
``abort`` once the run was stopped); upload-screenshot -> store PNG proof; complete -> report.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from app.core.excel_models import StepResult
from app.core.orchestrator import Orchestrator
from app.core.run_models import AgentComplete, valid_run_id

log = logging.getLogger(__name__)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024


class AgentRunGone(Exception):
    """The run is unknown, not remote, or no longer running (agent must abort)."""


def safe_png_name(filename: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(filename or "").name).lstrip(".")
    if not name.lower().endswith(".png") or len(name) > 160 or name.lower() == ".png":
        raise ValueError("screenshot must be a .png file with a short name")
    return name


def _dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class AgentHub:
    def __init__(self, orch: Orchestrator):
        self.orch = orch
        self.db = orch.db
        self.settings = orch.settings

    async def _running(self, run_id: str) -> dict:
        run = await self.db.get_run(run_id) if valid_run_id(run_id) else None
        if run is None or run["mode"] != "server" or run["status"] != "RUNNING":
            raise AgentRunGone(run_id)
        return run

    async def poll(self, agent_id: str) -> Optional[dict]:
        for run in await self.db.runs_with_status("PENDING"):
            if run["mode"] != "server" or not await self.db.claim_pending(run["id"], agent_id):
                continue
            creds = self.orch.pop_secret(run["id"])
            job = self.orch.job_from_run(run, creds)
            await self.orch.emit(run["id"], {"run_id": run["id"], "status": "INFO",
                                             "message": f"Claimed by agent {agent_id}",
                                             "sheet": None, "step_no": None, "process_step": None,
                                             "timestamp": None, "duration_ms": None,
                                             "screenshot_url": None})
            return job.agent_payload(f"/api/agent/runs/{run['id']}/template", creds is not None)
        return None

    async def template_path(self, run_id: str) -> Path:
        run = await self._running(run_id)
        return Path(run["template_path"])

    async def events(self, run_id: str, events: list[dict]) -> dict:
        """Store + broadcast; ``{"abort": true}`` tells the agent to stop the run."""
        try:
            await self._running(run_id)
        except AgentRunGone:
            return {"accepted": 0, "abort": True}
        for event in events:
            if event.get("final"):   # only the server announces the end of a run
                event = {k: v for k, v in event.items() if k not in ("final", "run_status")}
            await self.orch.emit(run_id, event)
        return {"accepted": len(events), "abort": False}

    async def save_screenshot(self, run_id: str, filename: str, data: bytes) -> str:
        await self._running(run_id)
        name = safe_png_name(filename)
        if len(data) > MAX_SCREENSHOT_BYTES:
            raise ValueError("screenshot too large")
        if not data.startswith(PNG_MAGIC):
            raise ValueError("file is not a PNG image")
        folder = self.settings.screenshots_dir / run_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(data)
        url = f"/artifacts/screenshots/{run_id}/{name}"
        await self.db.add_screenshot(run_id, path, url)
        return url

    async def complete(self, body: AgentComplete) -> dict:
        await self._running(body.run_id)
        folder = self.settings.screenshots_dir / body.run_id
        results = []
        for r in body.results:
            shot = None
            if r.screenshot_url:
                candidate = folder / Path(unquote(r.screenshot_url.replace("\\", "/").rsplit("/", 1)[-1])).name
                shot = candidate if candidate.is_file() else None
            results.append(StepResult(sheet=r.sheet, step_no=r.step_no, status=r.status,
                                      started_at=_dt(r.started_at), finished_at=_dt(r.finished_at),
                                      screenshot_path=shot, message=r.message, tested_by=r.tested_by))
        await self.orch.finish(body.run_id, results, body.status, body.error)
        return await self.db.get_run(body.run_id) or {}
