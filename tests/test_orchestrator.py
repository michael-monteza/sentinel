"""Executor planning/cleanup, profile store, restart recovery (no browser, no Ivanti)."""
from __future__ import annotations

import pytest

from app.core import run_executor
from app.core.database import Database
from app.core.excel_models import StepResult
from app.core.profiles import ProfileStore, strip_secrets
from app.core.run_models import RunCredentials, RunJob, RunRequest, target_key
from app.core.settings import Settings
from tests._helpers import PROFILE
from tests._server_helpers import PASSWORD, make_settings


class FakeRunner:
    def __init__(self, session, on_event):
        self.session, self.on_event = session, on_event
        self.started = self.closed = False
        self.calls: list = []

    async def start(self):
        self.started = True

    async def close(self):
        self.closed = True

    async def info(self, message, meta=None):
        await self.on_event({"status": "INFO", "message": message})

    async def skip_step(self, meta, message):
        return StepResult(sheet=meta.sheet, step_no=meta.step_no, status="INFO", message=message)

    async def run_step(self, meta, action, role=None, needs_session=True):
        self.calls.append((meta.sheet, meta.step_no, role))
        return StepResult(sheet=meta.sheet, step_no=meta.step_no, status="PASSED")


def job(tmp_path, baseline_path, **kw) -> RunJob:
    base = dict(run_id="run_x", target_url="https://itsm.example.test/HEAT/", template_path=baseline_path,
                sheets=["IT Asset - Discovery", "Incident (Self-Service)"], profile=PROFILE,
                credentials=RunCredentials(username="u", password=PASSWORD),
                screenshots_root=tmp_path, snapshots_dir=tmp_path, scenarios_dir=tmp_path)
    base.update(kw)
    return RunJob(**base)


async def test_execute_job_plans_selected_sheets_and_skips_epm_on_linux(tmp_path, baseline_path):
    runners, events, results = [], [], []

    def factory(session, on_event):
        runners.append(FakeRunner(session, on_event))
        return runners[0]

    async def sink(e):
        events.append(e)
    await run_executor.execute_job(job(tmp_path, baseline_path), sink, results, runner_factory=factory,
                                   api_factory=lambda cfg: None, host_platform="linux")
    runner = runners[0]
    assert runner.started and runner.closed and len(results) == 7 + 5
    assert {r.status for r in results[:7]} == {"INFO"}                  # EPM desktop steps skipped
    assert {c[2] for c in runner.calls} == {"Self Service"}
    assert runner.session.screenshots_dir == tmp_path / "run_x"
    assert "API checks disabled" in events[0]["message"]
    assert PASSWORD not in repr(events) and PASSWORD not in repr(runner.session)


async def test_execute_job_requires_login_and_known_sheets(tmp_path, baseline_path):
    async def sink(_e):
        pass
    with pytest.raises(ValueError, match="username and password"):
        await run_executor.execute_job(job(tmp_path, baseline_path, credentials=RunCredentials()),
                                       sink, [], runner_factory=FakeRunner, api_factory=lambda c: None)
    with pytest.raises(ValueError, match="sheets not found"):
        await run_executor.execute_job(job(tmp_path, baseline_path, sheets=["Missing"]), sink, [],
                                       runner_factory=FakeRunner, api_factory=lambda c: None)


async def test_cleanup_is_scoped_to_the_run_marker(tmp_path, baseline_path, monkeypatch):
    calls, notes = [], []

    async def fake_cleanup(api, collection, field, marker, **kw):
        calls.append((collection, field, marker, kw["mode"], kw["dry_run"], kw["max_records"]))
        from app.core.ivanti_ops import CleanupResult
        return CleanupResult(deleted=["a"])
    monkeypatch.setattr(run_executor, "cleanup_marked", fake_cleanup)

    async def sink(e):
        notes.append(e["message"])
    j = job(tmp_path, baseline_path, auto_cleanup=True)
    await run_executor.run_cleanup(j, object(), sink)
    assert calls == [("Incidents", "Subject", "[AUTO-TEST] Sentinel run_x", "startswith", False, 200),
                     ("ServiceReqs", "Subject", "[AUTO-TEST] Sentinel run_x", "startswith", False, 200)]
    assert notes[0] == "Auto-cleanup Incidents: 1 deleted, 0 already gone, 0 failed"
    notes.clear()
    await run_executor.run_cleanup(j, None, sink)
    assert "no Ivanti API credentials" in notes[0]


def test_run_request_never_exposes_secrets():
    req = RunRequest(target_url="itsm.example.test", template_id="t",
                     credentials={"username": "u", "password": PASSWORD, "api_key": "k-123"})
    assert PASSWORD not in repr(req) and PASSWORD not in str(req.public_dict())
    assert req.public_dict()["credentials"]["api_key_supplied"] is True
    assert req.credentials.api_mode() == "api_key"
    assert RunCredentials(username="u", password="p").api_mode() == "none"   # no implicit REST login
    assert target_key("https://ITSM.example.test/HEAT/Default.aspx#9") == target_key(
        "https://itsm.example.test/HEAT")


def test_strip_secrets_recursively():
    clean, removed = strip_secrets({"base_url": "x", "api_key": "k", "auth": {"password": "p",
                                    "api_key_env": "IVANTI_API_KEY"}, "roles": {"a": "b"}})
    assert clean == {"base_url": "x", "auth": {"api_key_env": "IVANTI_API_KEY"}, "roles": {"a": "b"}}
    assert removed == ["api_key", "auth.password"]


async def test_profile_store_and_restart_recovery(tmp_path):
    settings: Settings = make_settings(tmp_path)
    db = await Database(settings.sqlite_path).connect()
    try:
        store = ProfileStore(db, settings.profiles_dir)
        ids = {p["profile_id"]: p["source"] for p in await store.list()}
        assert ids["default_ivanti"] == "file"
        saved, removed = await store.save({"profile_id": "acme", "base_url": "https://acme.test",
                                           "password": "nope"})
        assert removed == ["password"] and "password" not in await store.get("acme")
        with pytest.raises(ValueError):
            await store.save({"profile_id": "../evil"})
        await db.create_run("run_a", "https://a.test", "https://a.test", "local", "RUNNING", None,
                            tmp_path / "t.xlsx", None, {})
        await db.create_run("run_b", "https://b.test", "https://b.test", "server", "PENDING", None,
                            tmp_path / "t.xlsx", None, {})
        from app.core.event_bus import EventBus
        from app.core.orchestrator import Orchestrator
        orch = Orchestrator(db, EventBus(), settings, store)
        await orch.recover()
        assert (await db.get_run("run_a"))["status"] == "FAILED"
        assert (await db.get_run("run_b"))["status"] == "PENDING" and orch.is_active("run_b")
        assert (await db.events("run_a"))[-1]["final"] is True
    finally:
        await db.close()


async def test_stop_while_a_local_run_finishes_logs_one_final_event(tmp_path):
    """run_20261206_212728: Stop pressed as the run ended logged 'Run ABORTED' then 'Run COMPLETED'."""
    import asyncio
    from app.core.event_bus import EventBus
    from app.core.orchestrator import Orchestrator
    settings: Settings = make_settings(tmp_path)
    db = await Database(settings.sqlite_path).connect()
    try:
        orch = Orchestrator(db, EventBus(), settings, ProfileStore(db, settings.profiles_dir))
        await db.create_run("run_c", "https://c.test", "https://c.test", "local", "RUNNING", None,
                            tmp_path / "t.xlsx", None, {})
        await asyncio.gather(orch.finish("run_c", [], "COMPLETED", None), orch.stop_run("run_c"),
                             orch.finish("run_c", [], "ABORTED", "aborted by user"))
        finals = [e for e in await db.events("run_c") if e.get("final")]
        assert len(finals) == 1 and finals[0]["run_status"] == "COMPLETED"
        assert (await db.get_run("run_c"))["status"] == "COMPLETED"
    finally:
        await db.close()
