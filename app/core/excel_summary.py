"""Recalculate the rollup ``Summary`` tab of an exported UAT report."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Mapping, Optional

from openpyxl.worksheet.worksheet import Worksheet

from app.core.excel_headers import normalize
from app.core.excel_models import SheetTotals

FUZZY_THRESHOLD = 0.8
_SHEET_REF = re.compile(r"'((?:[^']|'')+)'!|([A-Za-z0-9_.]+)!")


@dataclass
class SummaryLayout:
    header_row: int
    module_col: int
    passed_col: int
    failed_col: int
    not_run_col: Optional[int] = None
    pct_col: Optional[int] = None
    date_col: Optional[int] = None


def detect_layout(ws: Worksheet, scan_rows: int = 10) -> Optional[SummaryLayout]:
    max_col = min(ws.max_column, 30)
    for r in range(1, min(ws.max_row, scan_rows) + 1):
        cols: dict[str, int] = {}
        for c in range(1, max_col + 1):
            raw = ws.cell(row=r, column=c).value
            if not isinstance(raw, str):
                continue
            norm = normalize(raw)
            if norm in ("passed", "pass", "total passed"):
                cols.setdefault("passed", c)
            elif norm in ("failed", "fail", "total failed"):
                cols.setdefault("failed", c)
            elif raw.strip() in ("-", "–") or norm in ("not run", "na", "pending", "blocked"):
                cols.setdefault("not_run", c)
            elif raw.strip() == "%" or norm in ("pass rate", "percentage", "pct"):
                cols.setdefault("pct", c)
            elif norm.startswith("date"):
                cols.setdefault("date", c)
            elif norm in ("module", "modules", "sheet", "test sheet", "area", "test area"):
                cols.setdefault("module", c)
        if "passed" in cols and "failed" in cols:
            module_col = cols.get("module", 1)
            return SummaryLayout(r, module_col, cols["passed"], cols["failed"],
                                 cols.get("not_run"), cols.get("pct"), cols.get("date"))
    return None


def _referenced_sheets(ws: Worksheet, row: int) -> list[str]:
    names: list[str] = []
    for c in range(1, min(ws.max_column, 30) + 1):
        value = ws.cell(row=row, column=c).value
        text = getattr(value, "text", value)
        if isinstance(text, str) and text.startswith("="):
            for quoted, bare in _SHEET_REF.findall(text):
                names.append(quoted.replace("''", "'") if quoted else bare)
    return names


def resolve_module_row(label: str, ws: Worksheet, row: int, sheet_names: list[str],
                       aliases: Mapping[str, str]) -> Optional[str]:
    """Map a Summary module label to a test sheet: formula ref > alias > fuzzy."""
    for ref in _referenced_sheets(ws, row):
        if ref in sheet_names:
            return ref
    norm = normalize(label)
    for key, target in aliases.items():
        if normalize(key) == norm:
            for name in sheet_names:
                if name == target or name.strip() == target.strip():
                    return name
    scored = [(SequenceMatcher(None, norm, normalize(n)).ratio(), n) for n in sheet_names]
    best = max(scored, default=(0.0, None))
    return best[1] if best[0] >= FUZZY_THRESHOLD else None


def _num(value: object) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def update_summary(
    ws: Worksheet,
    totals: Mapping[str, SheetTotals],
    sheet_names: list[str],
    aliases: Optional[Mapping[str, str]] = None,
    run_date: Optional[date] = None,
) -> list[str]:
    """Write per-module counts and the Total row. Returns updated sheet names."""
    layout = detect_layout(ws)
    if layout is None:
        return []
    updated: list[str] = []
    data_rows: list[int] = []
    total_row: Optional[int] = None
    for r in range(layout.header_row + 1, ws.max_row + 1):
        label = ws.cell(row=r, column=layout.module_col).value
        if not isinstance(label, str) or not label.strip():
            continue
        if normalize(label).startswith(("total", "grand total", "overall")):
            total_row = r
            break
        data_rows.append(r)
        target = resolve_module_row(label, ws, r, sheet_names, aliases or {})
        if target is None or target not in totals:
            continue
        _write_counts(ws, layout, r, totals[target])
        if layout.date_col and run_date:
            ws.cell(row=r, column=layout.date_col).value = run_date
        updated.append(target)
    if total_row is not None:
        agg = SheetTotals()
        for r in data_rows:
            agg.passed += _num(ws.cell(row=r, column=layout.passed_col).value)
            agg.failed += _num(ws.cell(row=r, column=layout.failed_col).value)
            if layout.not_run_col:
                agg.not_run += _num(ws.cell(row=r, column=layout.not_run_col).value)
        _write_counts(ws, layout, total_row, agg)
    return updated


def _write_counts(ws: Worksheet, layout: SummaryLayout, row: int, t: SheetTotals) -> None:
    ws.cell(row=row, column=layout.passed_col).value = t.passed
    ws.cell(row=row, column=layout.failed_col).value = t.failed
    if layout.not_run_col:
        ws.cell(row=row, column=layout.not_run_col).value = t.not_run
    if layout.pct_col:
        cell = ws.cell(row=row, column=layout.pct_col)
        cell.value = round(t.pass_rate, 4)
        if cell.number_format in ("General", None):
            cell.number_format = "0%"
