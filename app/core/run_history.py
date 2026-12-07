"""Run history housekeeping: disk usage per run, delete one run, bulk cleanup of finished runs.

A run owns three things: its SQLite rows (run, events, screenshot rows), its proof folder
``screenshots_dir/<run_id>/`` and its exported report. Files are only ever removed from inside
``screenshots_dir`` / ``reports_dir``; active (PENDING/RUNNING) runs are never touched.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from app.core.database import Database
from app.core.excel_handler import report_path as default_report_path
from app.core.run_models import TERMINAL_STATUSES, valid_run_id
from app.core.settings import Settings


class ActiveRun(Exception):
    """The run is still PENDING/RUNNING (or holds its target lock)."""


@dataclass
class CleanupPlan:
    run_ids: list[str] = field(default_factory=list)
    orphan_dirs: list[str] = field(default_factory=list)
    orphan_reports: list[str] = field(default_factory=list)
    bytes: int = 0


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if path.is_dir():
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return 0


def run_files(settings: Settings, run: dict) -> list[Path]:
    """Existing files/folders that belong to the run, all inside the artifact folders."""
    run_id = run["id"]
    if not valid_run_id(run_id):
        return []
    paths = [settings.screenshots_dir / run_id, default_report_path(run_id, settings.reports_dir)]
    if run.get("report_path"):
        paths.append(Path(run["report_path"]))
    out: list[Path] = []
    for p in paths:
        root = settings.screenshots_dir if p.parent == settings.screenshots_dir else settings.reports_dir
        if p.exists() and _inside(p, root) and p.resolve() != root.resolve() and p not in out:
            out.append(p)
    return out


def disk_usage(settings: Settings, run: dict) -> dict:
    shots = settings.screenshots_dir / run["id"] if valid_run_id(run["id"]) else None
    pngs = sum(1 for _ in shots.glob("*.png")) if shots and shots.is_dir() else 0
    return {"disk_bytes": sum(_size(p) for p in run_files(settings, run)), "screenshot_count": pngs}


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _deletable(run: dict, active: bool) -> bool:
    return run["status"] in TERMINAL_STATUSES and not active


async def delete_run(db: Database, settings: Settings, run: dict, active: bool) -> dict:
    if not _deletable(run, active):
        raise ActiveRun(f"run {run['id']} is {run['status']}: stop it before deleting")
    files = run_files(settings, run)
    freed = sum(_size(p) for p in files)
    for p in files:
        _remove(p)
    events = await db.delete_run(run["id"])
    return {"run_id": run["id"], "events": events, "files": len(files), "bytes": freed}


def _older_than(run: dict, days: Optional[float]) -> bool:
    if days is None:
        return True
    try:
        created = datetime.strptime(run["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return created < datetime.now(timezone.utc) - timedelta(days=days)


async def plan_cleanup(db: Database, settings: Settings, is_active, *, older_than_days=None,
                       keep_last: Optional[int] = None, statuses: Optional[list[str]] = None,
                       orphans: bool = False, include_runs: bool = True) -> CleanupPlan:
    """Finished runs matching every given filter; ``keep_last`` spares the newest N finished runs."""
    runs = [r for r in await db.list_runs(100_000) if _deletable(r, is_active(r["id"]))]         if include_runs else []
    spared = {r["id"] for r in runs[: keep_last or 0]}
    wanted = {s.upper() for s in statuses} if statuses else None
    plan = CleanupPlan()
    for r in runs:
        if r["id"] in spared or (wanted and r["status"] not in wanted) or not _older_than(r, older_than_days):
            continue
        plan.run_ids.append(r["id"])
        plan.bytes += sum(_size(p) for p in run_files(settings, r))
    if orphans:
        known = await db.run_ids()
        if settings.screenshots_dir.is_dir():
            for d in sorted(settings.screenshots_dir.iterdir()):
                if d.is_dir() and valid_run_id(d.name) and d.name not in known:
                    plan.orphan_dirs.append(d.name)
                    plan.bytes += _size(d)
        if settings.reports_dir.is_dir():
            for f in sorted(settings.reports_dir.glob("Sentinel_UAT_Results_*.xlsx")):
                rid = f.stem.removeprefix("Sentinel_UAT_Results_")
                if valid_run_id(rid) and rid not in known:
                    plan.orphan_reports.append(f.name)
                    plan.bytes += _size(f)
    return plan


async def apply_cleanup(db: Database, settings: Settings, plan: CleanupPlan, is_active) -> dict:
    deleted, freed = [], 0
    for run_id in plan.run_ids:
        run = await db.get_run(run_id)
        if run is None or not _deletable(run, is_active(run_id)):
            continue   # finished meanwhile / restarted: never delete an active run
        freed += (await delete_run(db, settings, run, False))["bytes"]
        deleted.append(run_id)
    for name in plan.orphan_dirs:
        d = settings.screenshots_dir / name
        if valid_run_id(name) and _inside(d, settings.screenshots_dir):
            freed += _size(d)
            _remove(d)
    for name in plan.orphan_reports:
        f = settings.reports_dir / Path(name).name
        if _inside(f, settings.reports_dir) and f.is_file():
            freed += _size(f)
            _remove(f)
    return {"deleted_runs": deleted, "orphan_dirs": plan.orphan_dirs,
            "orphan_reports": plan.orphan_reports, "bytes": freed}
