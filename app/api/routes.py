"""REST routes: UAT template upload, client profiles, scenarios, runs, report export."""
from __future__ import annotations

import asyncio
import re
import secrets
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse

from app.core.excel_handler import parse_workbook
from app.core.orchestrator import RunConflict
from app.core.run_executor import excel_options
from app.core.run_models import RunRequest, valid_run_id
from app.core.templates import sheet_meta
from app.runners.scenario_dispatcher import load_scenarios

router = APIRouter(prefix="/api")
XLSX_MAGIC = b"PK\x03\x04"


def _state(request: Request) -> Any:
    return request.app.state


@router.get("/health")
async def health(request: Request) -> dict:
    s = _state(request).settings
    return {"status": "ok", "runner_mode": s.runner_mode, "agent_routes": s.agent_routes_enabled}


# ---------------------------------------------------------------- templates
@router.post("/templates/upload", status_code=201)
async def upload_template(request: Request, file: UploadFile = File(...),
                          profile_id: Optional[str] = Query(None)) -> dict:
    st = _state(request)
    filename = Path(file.filename or "").name
    if not filename.lower().endswith(".xlsx"):
        raise HTTPException(400, "only .xlsx workbooks are accepted")
    limit = st.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"workbook larger than {st.settings.max_upload_mb} MB")
    if not data.startswith(XLSX_MAGIC):
        raise HTTPException(400, "file is not a valid .xlsx workbook")
    template_id = f"tpl_{secrets.token_hex(6)}"
    safe = re.sub(r"[^\w .()-]", "_", filename)[-120:]
    path = st.settings.uploads_dir / f"{template_id}_{safe}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    profile = await st.profiles.get(profile_id) or {}
    try:
        parsed = await asyncio.to_thread(parse_workbook, path, **excel_options(profile))
    except Exception as e:  # noqa: BLE001 - corrupt workbook
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"could not parse workbook: {type(e).__name__}") from None
    if not parsed.sheets:
        path.unlink(missing_ok=True)
        raise HTTPException(422, "no executable test sheets detected in the workbook")
    meta = sheet_meta(parsed)
    await st.db.add_template(template_id, filename, path, meta["total_steps"], meta["sheets"])
    return {"template_id": template_id, "filename": filename, **meta}


@router.get("/templates")
async def list_templates(request: Request) -> list[dict]:
    return await _state(request).db.list_templates()


@router.get("/templates/{template_id}")
async def get_template(request: Request, template_id: str) -> dict:
    tpl = await _state(request).db.get_template(template_id)
    if tpl is None:
        raise HTTPException(404, "template not found")
    tpl.pop("path", None)   # server filesystem layout is not exposed
    return tpl


# ---------------------------------------------------------------- profiles / scenarios
@router.get("/profiles")
async def list_profiles(request: Request) -> list[dict]:
    return await _state(request).profiles.list()


@router.get("/profiles/{profile_id}")
async def get_profile(request: Request, profile_id: str) -> dict:
    profile = await _state(request).profiles.get(profile_id)
    if profile is None:
        raise HTTPException(404, "profile not found")
    return profile


@router.post("/profiles", status_code=201)
async def save_profile(request: Request, body: dict) -> dict:
    try:
        profile, removed = await _state(request).profiles.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"profile": profile, "removed_secret_fields": removed}


@router.get("/scenarios")
async def list_scenarios(request: Request) -> list[dict]:
    try:
        scenarios = load_scenarios(_state(request).settings.scenarios_dir)
    except ValueError as e:
        raise HTTPException(500, str(e)) from None
    return [{"name": s.name, "sheet": s.sheet, "steps": len(s.steps), "rules": len(s.rules)}
            for s in scenarios]


# ---------------------------------------------------------------- runs
async def _run_or_404(request: Request, run_id: str) -> dict:
    run = await _state(request).db.get_run(run_id) if valid_run_id(run_id) else None
    if run is None:
        raise HTTPException(404, "run not found")
    return run


@router.post("/runs/start", status_code=202)
async def start_run(request: Request, body: RunRequest) -> dict:
    try:
        run = await _state(request).orchestrator.start_run(body)
    except RunConflict as e:
        raise HTTPException(409, {"message": str(e), "active_run_id": e.active_run_id}) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"run_id": run["id"], "status": run["status"], "mode": run["mode"],
            "ws_url": f"/ws/logs/{run['id']}"}


@router.post("/runs/{run_id}/stop")
async def stop_run(request: Request, run_id: str) -> dict:
    await _run_or_404(request, run_id)
    run = await _state(request).orchestrator.stop_run(run_id)
    return {"run_id": run_id, "status": run["status"]}


@router.get("/runs")
async def list_runs(request: Request, limit: int = Query(50, ge=1, le=500),
                    status: Optional[str] = None) -> list[dict]:
    return [_public_run(r) for r in await _state(request).db.list_runs(limit, status)]


@router.get("/runs/{run_id}")
async def get_run(request: Request, run_id: str) -> dict:
    run = _public_run(await _run_or_404(request, run_id))
    run["event_counts"] = await _state(request).db.event_counts(run_id)
    return run


@router.get("/runs/{run_id}/events")
async def run_events(request: Request, run_id: str, after_seq: int = 0,
                     status: Optional[str] = None) -> list[dict]:
    await _run_or_404(request, run_id)
    return await _state(request).db.events(run_id, after_seq, status)


@router.get("/runs/{run_id}/export")
async def export_run(request: Request, run_id: str) -> FileResponse:
    run = await _run_or_404(request, run_id)
    path = Path(run["report_path"]) if run.get("report_path") else None
    if path is None or not path.is_file():
        raise HTTPException(404, f"report not available (run status: {run['status']})")
    return FileResponse(path, filename=path.name, media_type=(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))


def _public_run(run: dict) -> dict:
    out = {k: v for k, v in run.items() if k not in ("template_path", "report_path", "target_key")}
    out["report_ready"] = bool(run.get("report_path"))
    request = dict(out.get("request") or {})
    request.pop("profile", None)
    out["request"] = request
    return out
