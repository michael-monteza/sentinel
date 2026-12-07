"""FastAPI application (RUNNER_MODE=local | server).

Run with ``uvicorn app.main:app --host 0.0.0.0 --port 8000``. Tests build isolated apps with
``create_app(settings, executor=...)``.
"""
from __future__ import annotations

import logging
import mimetypes
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import agent_routes, history_routes, routes, ws
from app.core.agent_hub import AgentHub
from app.core.database import Database
from app.core.event_bus import EventBus
from app.core.orchestrator import Orchestrator
from app.core.profiles import ProfileStore
from app.core.run_executor import Executor, execute_job
from app.core.settings import Settings
from app.core.templates import register_presets

log = logging.getLogger("sentinel")
# Some Windows registries map .js to text/plain; scripts must be served as JavaScript.
mimetypes.add_type("text/javascript", ".js")


def create_app(settings: Optional[Settings] = None, executor: Optional[Executor] = None) -> FastAPI:
    settings = settings or Settings.from_env()
    if settings.runner_mode == "agent":
        log.warning("RUNNER_MODE=agent: start the polling worker with `python -m app.agent` instead")
    if settings.runner_mode == "server" and not settings.agent_token:
        log.warning("RUNNER_MODE=server without AGENT_TOKEN: agent routes are disabled")
    settings.ensure_dirs()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = await Database(settings.sqlite_path).connect()
        bus = EventBus()
        profiles = ProfileStore(db, settings.profiles_dir)
        orch = Orchestrator(db, bus, settings, profiles, executor or execute_job)
        await orch.recover()
        await register_presets(db, settings.templates_dir)
        app.state.db, app.state.bus, app.state.profiles = db, bus, profiles
        app.state.orchestrator, app.state.agent_hub = orch, AgentHub(orch)
        try:
            yield
        finally:
            await orch.shutdown()
            await db.close()

    app = FastAPI(title="Project Sentinel", version="0.3.0", lifespan=lifespan)
    app.state.settings = settings
    app.include_router(routes.router)
    app.include_router(history_routes.router)
    app.include_router(agent_routes.router)
    app.include_router(ws.router)
    # Only proof screenshots are public; the SQLite DB, uploads and reports stay private.
    app.mount("/artifacts/screenshots", StaticFiles(directory=settings.screenshots_dir,
                                                    check_dir=False), name="screenshots")
    # Vendored front-end assets (e.g. tailwind.js) so the dashboard works without internet access.
    app.mount("/vendor", StaticFiles(directory=settings.web_dir / "vendor", check_dir=False), name="vendor")

    @app.get("/", include_in_schema=False)
    async def index():
        page = settings.web_dir / "index.html"
        if page.is_file():
            return FileResponse(page)
        return JSONResponse({"service": "Project Sentinel", "mode": settings.runner_mode,
                             "docs": "/docs", "dashboard": "not built yet (Phase 4)"})

    @app.get("/history", include_in_schema=False)
    async def history_page():
        page = settings.web_dir / "history.html"
        if page.is_file():
            return FileResponse(page)
        return JSONResponse({"error": "history page missing"}, status_code=404)

    return app


app = create_app()
