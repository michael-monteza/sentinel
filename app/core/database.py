"""SQLite persistence (aiosqlite): templates, client profiles, runs, step events, screenshots.

Secrets never reach this layer: runs store ``RunRequest.public_dict()`` only.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY, filename TEXT NOT NULL, path TEXT NOT NULL, uploaded_at TEXT NOT NULL,
    total_steps INTEGER NOT NULL DEFAULT 0, sheets_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY, data_json TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, target_url TEXT NOT NULL, target_key TEXT NOT NULL, mode TEXT NOT NULL,
    status TEXT NOT NULL, template_id TEXT, template_path TEXT, profile_id TEXT,
    request_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, started_at TEXT,
    finished_at TEXT, totals_json TEXT, report_path TEXT, error TEXT, agent_id TEXT);
CREATE INDEX IF NOT EXISTS ix_runs_status ON runs(status, created_at);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts TEXT NOT NULL,
    sheet TEXT, step_no TEXT, status TEXT NOT NULL, payload_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS screenshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, path TEXT NOT NULL,
    url TEXT NOT NULL, created_at TEXT NOT NULL);
"""
_RUN_JSON = ("request_json", "totals_json")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_row(row: Optional[aiosqlite.Row]) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    for key in _RUN_JSON:
        data[key.removesuffix("_json")] = json.loads(data.pop(key) or "null")
    return data


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._db: Optional[aiosqlite.Connection] = None

    async def connect(self) -> "Database":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA foreign_keys=ON")
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        return self

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("database not connected")
        return self._db

    async def _write(self, sql: str, args: tuple = ()) -> int:
        cur = await self.db.execute(sql, args)
        await self.db.commit()
        return cur.lastrowid or 0

    async def _one(self, sql: str, args: tuple = ()) -> Optional[aiosqlite.Row]:
        async with self.db.execute(sql, args) as cur:
            return await cur.fetchone()

    async def _all(self, sql: str, args: tuple = ()) -> list[aiosqlite.Row]:
        async with self.db.execute(sql, args) as cur:
            return list(await cur.fetchall())

    # ------------------------------------------------------------ templates
    async def add_template(self, template_id: str, filename: str, path: Path, total_steps: int,
                           sheets: list[dict]) -> None:
        await self._write("INSERT INTO templates VALUES (?,?,?,?,?,?)",
                          (template_id, filename, str(path), now_iso(), total_steps, json.dumps(sheets)))

    async def get_template(self, template_id: str) -> Optional[dict]:
        row = await self._one("SELECT * FROM templates WHERE id=?", (template_id,))
        if row is None:
            return None
        data = dict(row)
        data["sheets"] = json.loads(data.pop("sheets_json"))
        return data

    async def list_templates(self) -> list[dict]:
        rows = await self._all("SELECT id, filename, uploaded_at, total_steps FROM templates "
                               "ORDER BY uploaded_at DESC")
        return [{**dict(r), "preset": r["id"].startswith("preset_")} for r in rows]

    async def delete_template(self, template_id: str) -> None:
        await self._write("DELETE FROM templates WHERE id=?", (template_id,))

    # ------------------------------------------------------------ profiles
    async def save_profile(self, profile_id: str, data: dict) -> None:
        await self._write("INSERT INTO profiles VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET "
                          "data_json=excluded.data_json, updated_at=excluded.updated_at",
                          (profile_id, json.dumps(data), now_iso()))

    async def get_profile(self, profile_id: str) -> Optional[dict]:
        row = await self._one("SELECT data_json FROM profiles WHERE id=?", (profile_id,))
        return json.loads(row["data_json"]) if row else None

    async def list_profiles(self) -> list[dict]:
        rows = await self._all("SELECT data_json FROM profiles ORDER BY id")
        return [json.loads(r["data_json"]) for r in rows]

    # ------------------------------------------------------------ runs
    async def create_run(self, run_id: str, target_url: str, key: str, mode: str, status: str,
                         template_id: Optional[str], template_path: Path, profile_id: Optional[str],
                         request: dict) -> None:
        await self._write(
            "INSERT INTO runs (id, target_url, target_key, mode, status, template_id, template_path,"
            " profile_id, request_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run_id, target_url, key, mode, status, template_id, str(template_path), profile_id,
             json.dumps(request), now_iso()))

    async def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "totals" in fields:
            fields["totals_json"] = json.dumps(fields.pop("totals"))
        cols = ", ".join(f"{k}=?" for k in fields)
        await self._write(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))

    async def get_run(self, run_id: str) -> Optional[dict]:
        return _run_row(await self._one("SELECT * FROM runs WHERE id=?", (run_id,)))

    async def list_runs(self, limit: int = 50, status: Optional[str] = None) -> list[dict]:
        if status:
            rows = await self._all("SELECT * FROM runs WHERE status=? ORDER BY created_at DESC, id DESC"
                                   " LIMIT ?", (status, limit))
        else:
            rows = await self._all("SELECT * FROM runs ORDER BY created_at DESC, id DESC LIMIT ?",
                                   (limit,))
        return [r for r in (_run_row(x) for x in rows) if r]

    async def runs_with_status(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        rows = await self._all(f"SELECT * FROM runs WHERE status IN ({marks}) ORDER BY created_at, id",
                               statuses)
        return [r for r in (_run_row(x) for x in rows) if r]

    async def delete_run(self, run_id: str) -> int:
        """Removes the run, its events and screenshot rows in one transaction; returns events removed."""
        cur = await self.db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
        removed = cur.rowcount
        await self.db.execute("DELETE FROM screenshots WHERE run_id=?", (run_id,))
        await self.db.execute("DELETE FROM runs WHERE id=?", (run_id,))
        await self.db.commit()
        return removed

    async def run_ids(self) -> set[str]:
        return {r["id"] for r in await self._all("SELECT id FROM runs")}

    async def claim_pending(self, run_id: str, agent_id: str) -> bool:
        """Atomic PENDING -> RUNNING hand-off to one agent."""
        cur = await self.db.execute(
            "UPDATE runs SET status='RUNNING', agent_id=?, started_at=? WHERE id=? AND status='PENDING'",
            (agent_id, now_iso(), run_id))
        await self.db.commit()
        return cur.rowcount == 1

    # ------------------------------------------------------------ events / screenshots
    async def add_event(self, run_id: str, event: dict) -> int:
        step = event.get("step_no")
        return await self._write(
            "INSERT INTO events (run_id, ts, sheet, step_no, status, payload_json) VALUES (?,?,?,?,?,?)",
            (run_id, event.get("timestamp") or now_iso(), event.get("sheet"),
             None if step is None else str(step), event.get("status") or "INFO", json.dumps(event)))

    async def events(self, run_id: str, after_seq: int = 0, status: Optional[str] = None) -> list[dict]:
        sql = "SELECT seq, payload_json FROM events WHERE run_id=? AND seq>?"
        args: tuple = (run_id, after_seq)
        if status:
            sql, args = sql + " AND status=?", (*args, status)
        rows = await self._all(sql + " ORDER BY seq", args)
        return [{**json.loads(r["payload_json"]), "seq": r["seq"]} for r in rows]

    async def event_counts(self, run_id: str) -> dict[str, int]:
        rows = await self._all("SELECT status, COUNT(*) AS n FROM events WHERE run_id=? GROUP BY status",
                               (run_id,))
        return {r["status"]: r["n"] for r in rows}

    async def add_screenshot(self, run_id: str, path: Path, url: str) -> None:
        await self._write("INSERT INTO screenshots (run_id, path, url, created_at) VALUES (?,?,?,?)",
                          (run_id, str(path), url, now_iso()))

    async def screenshots(self, run_id: str) -> list[dict]:
        rows = await self._all("SELECT path, url, created_at FROM screenshots WHERE run_id=? ORDER BY id",
                               (run_id,))
        return [dict(r) for r in rows]
