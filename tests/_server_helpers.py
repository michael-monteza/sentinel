"""Shared helpers for orchestrator / API / agent integration tests (no browser, no Ivanti)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from PIL import Image

from app.core.excel_handler import parse_workbook
from app.core.excel_models import StepResult
from app.core.run_executor import select_sheets
from app.core.settings import Settings
from app.runners.runner_models import StepMeta, make_event, screenshot_url, utc_now

TOKEN = "test-agent-token-123"
PASSWORD = "Sup3r-Secret!"
SHEET = "Incident (Self-Service)"


def make_settings(root: Path, mode: str = "local", **kw) -> Settings:
    scenarios = root / "scenarios"
    scenarios.mkdir(parents=True, exist_ok=True)
    return Settings(runner_mode=mode, artifacts_dir=root / "artifacts", sqlite_path=root / "sentinel.db",
                    scenarios_dir=scenarios, agent_token=TOKEN, **kw)


def run_body(template_id: str, target: str = "https://itsm-a.example.test/HEAT/Default.aspx",
             **kw) -> dict:
    body = {"target_url": target, "template_id": template_id, "sheets": [SHEET],
            "credentials": {"username": "analyst1", "password": PASSWORD, "role": "Self Service"}}
    body.update(kw)
    return body


class FakeExecutor:
    """Emits RUNNING/PASSED per step, writes real PNG proofs, optionally blocks on a gate."""

    def __init__(self, steps: int = 2, gate: Optional[asyncio.Event] = None, fail: bool = False):
        self.steps, self.gate, self.fail = steps, gate, fail
        self.jobs: list = []
        self.started = asyncio.Event()

    async def __call__(self, job, sink, results: list) -> None:
        self.jobs.append(job)
        sheet = select_sheets(parse_workbook(job.template_path), job.sheets)[0]
        for st in sheet.steps[: self.steps]:
            meta = StepMeta(sheet.name, st.step_no, st.process_step)
            t0 = utc_now()
            await sink(make_event(job.run_id, meta, "RUNNING"))
            self.started.set()
            if self.gate is not None:
                await self.gate.wait()
            if self.fail:
                raise RuntimeError("browser crashed")
            path = job.screenshots_root / job.run_id / f"incident_step_{st.step_no}_pass.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1920, 1400), "seagreen").save(path)
            await sink(make_event(job.run_id, meta, "PASSED", "ok", 12, screenshot_url(path)))
            results.append(StepResult(sheet=sheet.name, step_no=st.step_no, status="PASSED",
                                      started_at=t0, finished_at=utc_now(), screenshot_path=path,
                                      message="ok", tested_by=job.credentials.username))


def db_bytes(settings: Settings) -> bytes:
    """Raw SQLite bytes (main file + WAL) for secret-leak checks."""
    out = b""
    for suffix in ("", "-wal"):
        p = Path(str(settings.sqlite_path) + suffix)
        if p.exists():
            out += p.read_bytes()
    return out


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def upload_files(path: Path) -> dict:
    return {"file": (path.name, path.read_bytes(), XLSX_MIME)}


async def wait_for(predicate, timeout: float = 10.0, interval: float = 0.02):
    """Poll an async predicate until it returns a truthy value."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        value = await predicate()
        if value:
            return value
        if loop.time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(interval)
