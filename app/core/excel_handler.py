"""UAT workbook ingestion and report export for Project Sentinel.

Public API:
    parse_workbook(path)                    -> ParsedWorkbook
    export_report(template, results, ...)   -> ExportResult
    new_run_id()                            -> "run_YYYYmmdd_HHMMSS"

Parsing and layout detection live in ``excel_parser``/``excel_headers``;
Summary-tab and Evidence-sheet writers live in ``excel_summary``/``excel_evidence``.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Mapping, Optional, Union

from openpyxl import load_workbook

from app.core.excel_evidence import EvidenceEntry, build_evidence_sheet, to_excel_datetime
from app.core.excel_models import (
    ExportResult, ParsedWorkbook, SheetTotals, StepResult, TestSheet, TestStep,
)
from app.core.excel_parser import (
    DEFAULT_SKIP_KEYWORDS, cell_text, parse_loaded_workbook, parse_workbook, step_key,
)
from app.core.excel_summary import update_summary

__all__ = [
    "parse_workbook", "export_report", "new_run_id", "report_path", "status_cell_value",
    "DEFAULT_REPORTS_DIR",
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REPORTS_DIR = PROJECT_ROOT / "artifacts" / "reports"
REPORT_PATTERN = "Sentinel_UAT_Results_{run_id}.xlsx"
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_DATE_FMT = "yyyy-mm-dd hh:mm:ss"
NOT_RUN = "-"


def new_run_id(now: Optional[datetime] = None) -> str:
    return (now or datetime.now()).strftime("run_%Y%m%d_%H%M%S")


def report_path(run_id: str, reports_dir: Union[str, Path, None] = None) -> Path:
    if not _RUN_ID.match(run_id) or ".." in run_id:
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return Path(reports_dir or DEFAULT_REPORTS_DIR) / REPORT_PATTERN.format(run_id=run_id)


def status_cell_value(status: str) -> str:
    """Runner status -> value written into the worksheet Status column."""
    if status == "PASSED":
        return "PASSED"
    if status in ("FAILED", "SCHEMA_DRIFT"):
        return "FAILED"
    return NOT_RUN  # INFO / SKIPPED: step not executable in this environment


def _index_results(results: Iterable[StepResult], parsed: ParsedWorkbook
                   ) -> tuple[dict[tuple[str, str], StepResult], list[str]]:
    indexed: dict[tuple[str, str], StepResult] = {}
    unmatched: list[str] = []
    for res in results:
        try:
            sheet = parsed.get(res.sheet)
        except KeyError:
            unmatched.append(f"{res.sheet}#{res.step_no}")
            continue
        key = step_key(res.step_no)
        if not any(step_key(s.step_no) == key for s in sheet.steps):
            unmatched.append(f"{res.sheet}#{res.step_no}")
            continue
        indexed[(sheet.name, key)] = res  # last result for a step wins
    return indexed, unmatched


def _write_step(ws, sheet: TestSheet, step: TestStep, res: StepResult) -> None:
    cols = sheet.columns
    ws.cell(row=step.row, column=cols["status"]).value = status_cell_value(res.status)
    for field, value in (("start_date", res.started_at), ("end_date", res.finished_at)):
        if field in cols and value is not None:
            cell = ws.cell(row=step.row, column=cols[field])
            cell.value = to_excel_datetime(value)
            cell.number_format = _DATE_FMT
    if "tested_by" in cols and res.tested_by:
        ws.cell(row=step.row, column=cols["tested_by"]).value = res.tested_by


def _sheet_totals(ws, sheet: TestSheet) -> SheetTotals:
    totals = SheetTotals()
    for step in sheet.steps:
        value = cell_text(ws.cell(row=step.row, column=sheet.status_column).value).upper()
        if value in ("PASSED", "PASS"):
            totals.passed += 1
        elif value in ("FAILED", "FAIL"):
            totals.failed += 1
        else:
            totals.not_run += 1
    return totals


def _write_counters(ws, sheet: TestSheet, totals: SheetTotals) -> None:
    values = {"PASSED": totals.passed, "FAILED": totals.failed, "-": totals.not_run}
    for label, coord in sheet.counter_cells.items():
        ws[coord].value = values[label]


def export_report(
    template_path: Union[str, Path],
    results: Iterable[StepResult],
    run_id: Optional[str] = None,
    reports_dir: Union[str, Path, None] = None,
    *,
    reset_unexecuted: bool = True,
    extra_aliases: Optional[Mapping[str, Iterable[str]]] = None,
    summary_aliases: Optional[Mapping[str, str]] = None,
    skip_keywords: Iterable[str] = DEFAULT_SKIP_KEYWORDS,
    run_date: Optional[date] = None,
) -> ExportResult:
    """Clone the template, write results, recalc counters/Summary, add Evidence.

    The template is never modified; output goes to
    ``{reports_dir}/Sentinel_UAT_Results_{run_id}.xlsx``. When
    ``reset_unexecuted`` is true, steps without a result are marked ``-`` so
    stale statuses from the template never leak into the report.
    """
    template_path = Path(template_path)
    run_id = run_id or new_run_id()
    out_path = report_path(run_id, reports_dir)
    if out_path.resolve() == template_path.resolve():
        raise ValueError("Refusing to overwrite the master template")
    results = list(results)
    wb = load_workbook(template_path)
    parsed = parse_loaded_workbook(wb, template_path, extra_aliases, skip_keywords)
    indexed, unmatched = _index_results(results, parsed)

    totals: dict[str, SheetTotals] = {}
    evidence: list[EvidenceEntry] = []
    for sheet in parsed.sheets:
        ws = wb[sheet.name]
        for step in sheet.steps:
            res = indexed.get((sheet.name, step_key(step.step_no)))
            if res is None:
                if reset_unexecuted:
                    ws.cell(row=step.row, column=sheet.status_column).value = NOT_RUN
                continue
            _write_step(ws, sheet, step, res)
            evidence.append(EvidenceEntry(
                sheet=sheet.name, step_no=step.step_no, process_step=step.process_step,
                status=res.status, timestamp=res.finished_at or res.started_at,
                message=res.message, screenshot_path=res.screenshot_path,
            ))
        totals[sheet.name] = _sheet_totals(ws, sheet)
        _write_counters(ws, sheet, totals[sheet.name])

    updated: list[str] = []
    if parsed.summary_sheet:
        updated = update_summary(
            wb[parsed.summary_sheet], totals, [s.name for s in parsed.sheets],
            summary_aliases, run_date or date.today(),
        )
    embedded = build_evidence_sheet(wb, evidence)
    wb.calculation.fullCalcOnLoad = True
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    wb.close()
    return ExportResult(
        run_id=run_id, output_path=out_path, sheet_totals=totals,
        evidence_rows=len(evidence), thumbnails_embedded=embedded,
        summary_rows_updated=updated, unmatched_results=unmatched,
    )
