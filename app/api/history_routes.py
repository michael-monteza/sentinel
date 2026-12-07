"""Run history page API: list runs with disk usage, delete one run, bulk cleanup (dry run first)."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.routes import _public_run, _run_or_404
from app.core import run_history
from app.core.run_models import TERMINAL_STATUSES

router = APIRouter(prefix="/api")


class CleanupRequest(BaseModel):
    older_than_days: Optional[float] = Field(None, ge=0)
    keep_last: Optional[int] = Field(None, ge=0)
    statuses: Optional[list[str]] = None
    all_finished: bool = False
    orphans: bool = False
    dry_run: bool = True
    # From the preview: a real cleanup deletes only items the user saw listed (no surprises if a run
    # finished between preview and confirm).
    run_ids: Optional[list[str]] = None
    orphan_dirs: Optional[list[str]] = None
    orphan_reports: Optional[list[str]] = None


def _active(request: Request):
    orch = request.app.state.orchestrator
    return orch.is_active


@router.get("/history")
async def history(request: Request, limit: int = Query(500, ge=1, le=5000)) -> dict:
    st = request.app.state
    runs = await st.db.list_runs(limit)
    usage = await asyncio.to_thread(lambda: [run_history.disk_usage(st.settings, r) for r in runs])
    out = []
    for run, use in zip(runs, usage):
        item = {**_public_run(run), **use}
        item["deletable"] = run["status"] in TERMINAL_STATUSES and not st.orchestrator.is_active(run["id"])
        out.append(item)
    return {"runs": out, "total_bytes": sum(u["disk_bytes"] for u in usage)}


@router.delete("/runs/{run_id}")
async def delete_run(request: Request, run_id: str) -> dict:
    st = request.app.state
    run = await _run_or_404(request, run_id)
    try:
        return await run_history.delete_run(st.db, st.settings, run, st.orchestrator.is_active(run_id))
    except run_history.ActiveRun as e:
        raise HTTPException(409, str(e)) from None


@router.post("/runs/cleanup")
async def cleanup(request: Request, body: CleanupRequest) -> dict:
    st = request.app.state
    if body.statuses:
        bad = [s for s in body.statuses if s.upper() not in TERMINAL_STATUSES]
        if bad:
            raise HTTPException(400, f"only finished statuses can be cleaned up, not {bad}")
    filtered = body.older_than_days is not None or body.keep_last is not None or bool(body.statuses)
    if not (filtered or body.all_finished or body.orphans):
        raise HTTPException(400, "choose a filter (older_than_days, keep_last, statuses), "
                                 "all_finished or orphans")
    plan = await run_history.plan_cleanup(
        st.db, st.settings, _active(request), older_than_days=body.older_than_days,
        keep_last=body.keep_last, statuses=body.statuses, orphans=body.orphans,
        include_runs=filtered or body.all_finished)
    if body.dry_run:
        return {"dry_run": True, **asdict(plan)}
    for name in ("run_ids", "orphan_dirs", "orphan_reports"):
        seen = getattr(body, name)
        if seen is not None:
            setattr(plan, name, [x for x in getattr(plan, name) if x in set(seen)])
    return {"dry_run": False, **await run_history.apply_cleanup(st.db, st.settings, plan, _active(request))}
