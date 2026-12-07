"""Dynamic parser for arbitrary UAT test-script workbooks."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping, Optional, Union

from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from app.core.excel_headers import (
    find_header_row, is_executable_layout, merge_aliases, normalize,
)
from app.core.excel_summary import detect_layout
from app.core.excel_models import ParsedWorkbook, SkippedSheet, StepNo, TestSheet, TestStep

DEFAULT_SKIP_KEYWORDS = (
    "summary", "rollup", "roll up", "dashboard", "overview", "cover",
    "instruction", "evidence", "changelog", "revision history", "legend",
)
_COUNTER_LABELS = {
    "passed": "PASSED", "pass": "PASSED",
    "failed": "FAILED", "fail": "FAILED",
    "not run": "-", "not executed": "-", "na": "-", "n a": "-", "pending": "-",
}
_DASHES = {"-", "–", "—"}


def cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def coerce_step_no(value: object) -> Optional[StepNo]:
    """1.0 -> 1, '3' -> 3, 'TC-01' -> 'TC-01', blank -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else str(value)
    text = str(value).strip()
    if not text:
        return None
    return int(text) if text.isdigit() else text


def step_key(value: object) -> str:
    """Normalised key used to match runner results to worksheet rows."""
    coerced = coerce_step_no(value)
    return "" if coerced is None else str(coerced).strip().lower()


def counter_label(value: object) -> Optional[str]:
    if value is None or not isinstance(value, str):
        return None
    if value.strip() in _DASHES:
        return "-"
    return _COUNTER_LABELS.get(normalize(value))


def _date_value(value: object) -> Optional[Union[datetime, str]]:
    if value is None or isinstance(value, datetime):
        return value
    text = cell_text(value)
    return text or None


def _is_step_row(step_no: Optional[StepNo], process_step: str, steps: str) -> bool:
    if process_step:
        return True
    if isinstance(step_no, int):
        return True
    return bool(step_no) and bool(steps)


def _counter_cell(ws: Worksheet, row: int, status_col: int, max_col: int) -> Optional[tuple[str, str]]:
    for col in range(1, min(max_col, status_col + 1) + 1):
        label = counter_label(ws.cell(row=row, column=col).value)
        if label:
            value_col = status_col if col != status_col else col + 1
            return label, ws.cell(row=row, column=value_col).coordinate
    return None


def parse_sheet(ws: Worksheet, index: int, header_row: int, columns: dict[str, int],
                headers: dict[str, str]) -> TestSheet:
    def get(row: int, field: str) -> object:
        col = columns.get(field)
        return ws.cell(row=row, column=col).value if col else None

    steps: list[TestStep] = []
    counters: dict[str, str] = {}
    max_col = ws.max_column  # openpyxl recomputes this on every access
    for r in range(header_row + 1, ws.max_row + 1):
        step_no = coerce_step_no(get(r, "step_no"))
        process_step = cell_text(get(r, "process_step"))
        body = cell_text(get(r, "steps"))
        if _is_step_row(step_no, process_step, body):
            steps.append(TestStep(
                row=r, step_no=step_no, process_step=process_step,
                module=cell_text(get(r, "module")) or None, steps=body,
                scenario=cell_text(get(r, "scenario")),
                expected_output=cell_text(get(r, "expected_output")),
                reference=cell_text(get(r, "reference")) or None,
                status=cell_text(get(r, "status")) or None,
                tested_by=cell_text(get(r, "tested_by")) or None,
                start_date=_date_value(get(r, "start_date")),
                end_date=_date_value(get(r, "end_date")),
            ))
            continue
        found = _counter_cell(ws, r, columns["status"], max_col)
        if found and found[0] not in counters:
            counters[found[0]] = found[1]
    modules = Counter(s.module for s in steps if s.module)
    return TestSheet(
        name=ws.title, index=index, header_row=header_row, columns=columns,
        headers=headers, steps=steps, counter_cells=counters,
        module=modules.most_common(1)[0][0] if modules else None,
    )


def _looks_like_rollup(ws: Worksheet) -> bool:
    return detect_layout(ws) is not None


def parse_loaded_workbook(
    wb: Workbook,
    source_path: Union[str, Path] = "",
    extra_aliases: Optional[Mapping[str, Iterable[str]]] = None,
    skip_keywords: Iterable[str] = DEFAULT_SKIP_KEYWORDS,
) -> ParsedWorkbook:
    aliases = merge_aliases(extra_aliases)
    keywords = tuple(normalize(k) for k in skip_keywords)
    sheets: list[TestSheet] = []
    skipped: list[SkippedSheet] = []
    summary_sheet: Optional[str] = None
    for index, ws in enumerate(wb.worksheets):
        name_norm = normalize(ws.title)
        rollup = _looks_like_rollup(ws)
        if rollup and summary_sheet is None and any(k in name_norm for k in ("summary", "rollup", "roll up")):
            summary_sheet = ws.title
        if any(k and re.search(r"\b" + re.escape(k), name_norm) for k in keywords):
            skipped.append(SkippedSheet(name=ws.title, reason="rollup/summary tab name"))
            continue
        header_row, columns = find_header_row(ws, aliases)
        if header_row is None or not is_executable_layout(columns):
            reason = "rollup table" if rollup else "no test-script header row detected"
            skipped.append(SkippedSheet(name=ws.title, reason=reason))
            if rollup and summary_sheet is None:
                summary_sheet = ws.title
            continue
        headers = {f: cell_text(ws.cell(row=header_row, column=c).value) for f, c in columns.items()}
        sheet = parse_sheet(ws, index, header_row, columns, headers)
        if not sheet.steps:
            skipped.append(SkippedSheet(name=ws.title, reason="no step rows"))
            continue
        sheets.append(sheet)
    return ParsedWorkbook(
        source_path=str(source_path), sheet_names=list(wb.sheetnames),
        sheets=sheets, skipped=skipped, summary_sheet=summary_sheet,
    )


def parse_workbook(
    path: Union[str, Path],
    extra_aliases: Optional[Mapping[str, Iterable[str]]] = None,
    skip_keywords: Iterable[str] = DEFAULT_SKIP_KEYWORDS,
) -> ParsedWorkbook:
    """Parse any UAT ``.xlsx`` workbook into structured models."""
    path = Path(path)
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError(f"Unsupported workbook type: {path.suffix}")
    wb = load_workbook(path)
    try:
        return parse_loaded_workbook(wb, path, extra_aliases, skip_keywords)
    finally:
        wb.close()
