"""Remote agent routes (RUNNER_MODE=server), secured with the shared ``X-Agent-Token``."""
from __future__ import annotations

import hmac
import re
from typing import Any, Union

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse

from app.core.agent_hub import MAX_SCREENSHOT_BYTES, AgentRunGone
from app.core.run_models import AgentComplete

router = APIRouter(prefix="/api/agent")
_AGENT_ID = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")


async def require_agent(request: Request, x_agent_token: str = Header(default=""),
                        x_agent_id: str = Header(default="agent")) -> str:
    settings = request.app.state.settings
    if not settings.agent_routes_enabled:
        raise HTTPException(404, "agent routes are disabled (RUNNER_MODE=server and AGENT_TOKEN required)")
    if not x_agent_token or not hmac.compare_digest(x_agent_token.encode(), settings.agent_token.encode()):
        raise HTTPException(401, "invalid agent token")
    if not _AGENT_ID.match(x_agent_id):
        raise HTTPException(400, "invalid X-Agent-Id")
    return x_agent_id


def _hub(request: Request) -> Any:
    return request.app.state.agent_hub


@router.post("/poll")
async def poll(request: Request, agent_id: str = Depends(require_agent)) -> Any:
    job = await _hub(request).poll(agent_id)
    return job if job is not None else Response(status_code=204)


@router.get("/runs/{run_id}/template")
async def template(request: Request, run_id: str, _: str = Depends(require_agent)) -> FileResponse:
    try:
        path = await _hub(request).template_path(run_id)
    except AgentRunGone:
        raise HTTPException(409, "run is not running on an agent") from None
    if not path.is_file():
        raise HTTPException(404, "template file missing on server")
    return FileResponse(path, filename=path.name)


@router.post("/events")
async def events(request: Request, body: Union[dict, list[dict]],
                 _: str = Depends(require_agent)) -> dict:
    """Body: one event, a list of events, or ``{"run_id": ..., "events": [...]}``."""
    if isinstance(body, dict) and "events" in body:
        batch, run_id = list(body["events"]), body.get("run_id")
    else:
        batch = body if isinstance(body, list) else [body]
        run_id = batch[0].get("run_id") if batch else None
    if not run_id or any(e.get("run_id") not in (None, run_id) for e in batch):
        raise HTTPException(400, "every event needs the same run_id")
    return await _hub(request).events(str(run_id), batch)


@router.post("/upload-screenshot", status_code=201)
async def upload_screenshot(request: Request, run_id: str = Form(...), file: UploadFile = File(...),
                            _: str = Depends(require_agent)) -> dict:
    data = await file.read(MAX_SCREENSHOT_BYTES + 1)
    try:
        url = await _hub(request).save_screenshot(run_id, file.filename or "", data)
    except AgentRunGone:
        raise HTTPException(409, "run is not running on an agent") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"screenshot_url": url}


@router.post("/complete")
async def complete(request: Request, body: AgentComplete, _: str = Depends(require_agent)) -> dict:
    try:
        run = await _hub(request).complete(body)
    except AgentRunGone:
        raise HTTPException(409, "run is not running on an agent") from None
    return {"run_id": body.run_id, "status": run.get("status")}
