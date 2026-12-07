"""Pydantic models shared by the UAT workbook parser and report exporter."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field

StepNo = Union[int, str]
ResultStatus = Literal["PASSED", "FAILED", "SCHEMA_DRIFT", "INFO", "SKIPPED"]

# Canonical column keys recognised by the header matcher.
CANONICAL_FIELDS = (
    "step_no", "process_step", "module", "tested_by", "start_date",
    "end_date", "steps", "status", "reference", "scenario", "expected_output",
)


class TestStep(BaseModel):
    """One executable row of a UAT worksheet."""

    __test__ = False  # keep pytest from collecting this model

    row: int = Field(description="1-based Excel row number")
    step_no: Optional[StepNo] = None
    process_step: str = ""
    module: Optional[str] = None
    steps: str = ""
    scenario: str = ""
    expected_output: str = ""
    reference: Optional[str] = None
    status: Optional[str] = None
    tested_by: Optional[str] = None
    start_date: Optional[Union[datetime, str]] = None
    end_date: Optional[Union[datetime, str]] = None


class TestSheet(BaseModel):
    """An executable worksheet with its dynamically detected column layout."""

    __test__ = False

    name: str = Field(description="Exact worksheet title, whitespace preserved")
    index: int
    header_row: int
    columns: dict[str, int] = Field(description="canonical field -> 1-based column")
    headers: dict[str, str] = Field(description="canonical field -> raw header text")
    steps: list[TestStep]
    counter_cells: dict[str, str] = Field(
        default_factory=dict,
        description="'PASSED'/'FAILED'/'-' -> coordinate of the per-sheet counter value",
    )
    module: Optional[str] = None

    @property
    def status_column(self) -> int:
        return self.columns["status"]


class SkippedSheet(BaseModel):
    name: str
    reason: str


class ParsedWorkbook(BaseModel):
    source_path: str
    sheet_names: list[str]
    sheets: list[TestSheet]
    skipped: list[SkippedSheet] = Field(default_factory=list)
    summary_sheet: Optional[str] = None

    def get(self, name: str) -> TestSheet:
        for sheet in self.sheets:
            if sheet.name == name:
                return sheet
        for sheet in self.sheets:  # tolerant fallback for whitespace drift
            if sheet.name.strip() == name.strip():
                return sheet
        raise KeyError(name)

    @property
    def total_steps(self) -> int:
        return sum(len(s.steps) for s in self.sheets)


class StepResult(BaseModel):
    """Outcome of one executed step, produced by the runners."""

    sheet: str
    step_no: StepNo
    status: ResultStatus
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    screenshot_path: Optional[Path] = None
    message: str = ""
    tested_by: Optional[str] = None


class SheetTotals(BaseModel):
    passed: int = 0
    failed: int = 0
    not_run: int = 0

    @property
    def executed(self) -> int:
        return self.passed + self.failed

    @property
    def pass_rate(self) -> float:
        return self.passed / self.executed if self.executed else 0.0


class ExportResult(BaseModel):
    run_id: str
    output_path: Path
    sheet_totals: dict[str, SheetTotals]
    evidence_rows: int
    thumbnails_embedded: int
    summary_rows_updated: list[str] = Field(default_factory=list)
    unmatched_results: list[str] = Field(default_factory=list)
