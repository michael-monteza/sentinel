"""UAT workbook templates: sheet metadata for the dashboard and pre-loaded (preset) workbooks.

Any ``.xlsx`` dropped into ``artifacts/templates/`` is registered at startup as a preset
(``preset_<slug>``) so it can be picked in the dashboard without uploading it.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.core.database import Database
from app.core.excel_handler import parse_workbook
from app.core.excel_models import ParsedWorkbook
from app.core.ivanti_config import slugify

log = logging.getLogger(__name__)


def sheet_meta(parsed: ParsedWorkbook) -> dict:
    return {"sheets": [{"name": s.name, "steps": len(s.steps), "module": s.module,
                        "status_header": s.headers.get("status")} for s in parsed.sheets],
            "skipped": [s.model_dump() for s in parsed.skipped],
            "summary_sheet": parsed.summary_sheet, "total_steps": parsed.total_steps}


def preset_id(path: Path) -> str:
    return f"preset_{slugify(path.stem, 48)}"


async def register_presets(db: Database, directory: Path) -> list[str]:
    """Parse and register every workbook in ``directory`` not yet known (by id + path).
    Presets whose file was removed are unregistered so the dashboard never offers them."""
    added: list[str] = []
    for tpl in await db.list_templates():
        if tpl["preset"]:
            known = await db.get_template(tpl["id"])
            if known is not None and not Path(known["path"]).is_file():
                log.warning("preset template %s is gone from disk; unregistering", tpl["filename"])
                await db.delete_template(tpl["id"])
    for path in sorted(Path(directory).glob("*.xlsx")):
        if path.name.startswith("~$"):   # Excel lock files
            continue
        tid = preset_id(path)
        known = await db.get_template(tid)
        if known is not None and Path(known["path"]) == path:
            continue
        try:
            parsed = await asyncio.to_thread(parse_workbook, path)
        except Exception as e:  # noqa: BLE001 - one bad preset must not stop the server
            log.warning("skipping preset template %s: %s", path.name, type(e).__name__)
            continue
        if not parsed.sheets:
            continue
        meta = sheet_meta(parsed)
        if known is not None:
            await db.delete_template(tid)
        await db.add_template(tid, path.name, path, meta["total_steps"], meta["sheets"])
        added.append(tid)
    return added
