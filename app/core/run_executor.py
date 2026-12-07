"""Executes one RunJob end-to-end: parse workbook -> plan -> Playwright/API steps -> cleanup.

Shared by the in-process orchestrator (RUNNER_MODE=local) and the polling agent. Results are
appended to the caller's list step by step, so an aborted run still yields a partial report.
"""
from __future__ import annotations

import logging
import sys
from typing import Any, Awaitable, Callable, Optional

from app.core.excel_handler import DEFAULT_SKIP_KEYWORDS, parse_workbook
from app.core.excel_models import ParsedWorkbook, StepResult, TestSheet
from app.core.ivanti_config import IvantiConfig
from app.core.ivanti_ops import CleanupRefused, cleanup_marked, open_client
from app.core.ivanti_errors import IvantiError
from app.core.run_models import RunJob
from app.runners.action_registry import run_marker
from app.runners.base_runner import BaseRunner
from app.runners.runner_models import Credentials, RunSession, make_event
from app.runners.scenario_dispatcher import PlannedStep, ScenarioDispatcher, load_scenarios

log = logging.getLogger(__name__)
EventSink = Callable[[dict], Awaitable[None]]
Executor = Callable[[RunJob, EventSink, list], Awaitable[None]]
CLEANUP_MAX_RECORDS = 200   # one run never creates more; anything larger is refused


def excel_options(profile: dict[str, Any]) -> dict[str, Any]:
    excel = profile.get("excel") or {}
    return {"extra_aliases": excel.get("header_aliases") or None,
            "skip_keywords": excel.get("skip_sheet_keywords") or DEFAULT_SKIP_KEYWORDS}


def select_sheets(parsed: ParsedWorkbook, wanted: list[str]) -> list[TestSheet]:
    """Empty selection = all executable sheets; names match exactly, then whitespace-tolerant."""
    if not wanted:
        return list(parsed.sheets)
    picked, missing = [], []
    for name in wanted:
        try:
            picked.append(parsed.get(name))
        except KeyError:
            missing.append(name)
    if missing:
        raise ValueError(f"sheets not found in workbook: {missing}")
    return picked


def build_plan(job: RunJob, dispatcher: ScenarioDispatcher, parsed: ParsedWorkbook) -> list[PlannedStep]:
    plan: list[PlannedStep] = []
    for sheet in select_sheets(parsed, job.sheets):
        plan.extend(dispatcher.plan_sheet(sheet))
    by_name = {s.name: s for s in dispatcher.scenarios}
    for name in job.scenarios:
        if name not in by_name:
            raise ValueError(f"unknown scenario: {name!r}")
        plan.extend(dispatcher.plan_scenario(by_name[name]))
    return plan


def make_session(job: RunJob) -> RunSession:
    cred = job.credentials
    if not cred.has_ui_login:
        raise ValueError("username and password are required for UI execution")
    execution = job.profile.get("execution") or {}
    return RunSession(
        run_id=job.run_id, base_url=job.target_url,
        credentials=Credentials(cred.username, cred.password.get_secret_value()),
        default_role=cred.role or None, roles=dict(job.profile.get("roles") or {}),
        headless=job.headless,
        step_timeout_s=float(execution.get("step_timeout_seconds") or job.step_timeout_s),
        screenshots_root=job.screenshots_root, snapshots_dir=job.snapshots_dir, profile=job.profile)


async def execute_job(job: RunJob, on_event: EventSink, results: list[StepResult], *,
                      runner_factory: Optional[Callable[..., Any]] = None,
                      api_factory: Optional[Callable[[IvantiConfig], Any]] = None,
                      host_platform: str = sys.platform) -> None:
    parsed = parse_workbook(job.template_path, **excel_options(job.profile))
    dispatcher = ScenarioDispatcher(load_scenarios(job.scenarios_dir), job.profile, host_platform)
    plan = build_plan(job, dispatcher, parsed)
    session = make_session(job)
    verify_tls = bool((job.profile.get("api") or {}).get("verify_tls", True))
    cfg = IvantiConfig.from_payload(job.credentials.ivanti_payload(job.target_url, verify_tls))
    api = (api_factory or open_client)(cfg)
    runner = (runner_factory or BaseRunner)(session, on_event)
    await on_event(make_event(job.run_id, None, "INFO",
                              f"Planned {len(plan)} step(s); API checks "
                              f"{'enabled' if api else 'disabled (UI-only)'}"))
    try:
        await runner.start()
        try:
            for step in plan:   # one at a time: partial results survive an abort
                results.extend(await dispatcher.execute([step], runner, api))
        finally:
            await runner.close()
        if job.auto_cleanup:
            await run_cleanup(job, api, on_event)
    finally:
        if api is not None:
            await api.aclose()


async def run_cleanup(job: RunJob, api: Any, on_event: EventSink) -> None:
    """Delete only records carrying THIS run's marker, in the profile's cleanup targets."""
    targets = (job.profile.get("execution") or {}).get("cleanup_targets") or []

    async def note(msg: str) -> None:
        await on_event(make_event(job.run_id, None, "INFO", msg))
    if api is None:
        await note("Auto-cleanup skipped: no Ivanti API credentials for this run")
        return
    if not targets:
        await note("Auto-cleanup skipped: profile has no execution.cleanup_targets")
        return
    marker = run_marker(job.run_id)
    for t in targets:
        collection, field = t.get("collection"), t.get("marker_field")
        if not collection or not field:
            continue
        try:
            res = await cleanup_marked(api, collection, field, marker, dry_run=False,
                                       confirm=lambda _rows: True,   # the run's auto_cleanup flag
                                       mode="startswith", max_records=CLEANUP_MAX_RECORDS)
        except (CleanupRefused, IvantiError) as e:
            await note(f"Auto-cleanup {collection}: {type(e).__name__}: {e}")
            continue
        await note(f"Auto-cleanup {collection}: {len(res.deleted)} deleted, "
                   f"{len(res.already_gone)} already gone, {len(res.failed)} failed")
