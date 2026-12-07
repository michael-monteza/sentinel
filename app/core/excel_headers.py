"""Fuzzy header matching for arbitrary UAT workbook layouts."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable, Mapping, Optional

from openpyxl.worksheet.worksheet import Worksheet

DEFAULT_ALIASES: dict[str, tuple[str, ...]] = {
    "step_no": ("no", "no.", "#", "step no", "step number", "step #", "test id",
                "tc id", "test case id", "seq", "sequence", "sl no", "s no"),
    "process_step": ("business process steps", "business process step",
                     "process step", "process steps", "test case", "test case name",
                     "test name", "title", "business process"),
    "module": ("module", "application", "component", "functional area", "area"),
    "tested_by": ("tested by", "tester", "executed by", "performed by"),
    "start_date": ("start date", "date started", "start time", "started", "start"),
    "end_date": ("end date", "date completed", "end time", "completed", "finish date", "end"),
    "steps": ("steps", "test steps", "procedure", "actions", "instructions",
              "steps to execute", "test procedure"),
    "status": ("status", "result", "test result", "pass fail", "outcome",
               "execution status", "test status"),
    "reference": ("reference", "references", "ref", "ref doc"),
    "scenario": ("scenario", "test scenario", "objective", "description"),
    "expected_output": ("expected output", "expected result", "expected results",
                        "expected outcome", "expected"),
}

MATCH_THRESHOLD = 0.78
_NON_ALNUM = re.compile(r"[^a-z0-9#]+")


def normalize(text: object) -> str:
    """Lower-case, collapse punctuation/newlines to single spaces."""
    if text is None:
        return ""
    return _NON_ALNUM.sub(" ", str(text).lower()).strip()


def merge_aliases(extra: Optional[Mapping[str, Iterable[str]]] = None) -> dict[str, tuple[str, ...]]:
    aliases = {k: tuple(v) for k, v in DEFAULT_ALIASES.items()}
    for field, values in (extra or {}).items():
        aliases[field] = tuple(values) + aliases.get(field, ())
    return aliases


def score_header(header: str, alias: str) -> float:
    """Similarity of a normalized header against a normalized alias (0..1)."""
    if not header or not alias:
        return 0.0
    if header == alias:
        return 1.0
    words = header.split()
    alias_words = alias.split()
    # "Status (PASSED/ FAILED)" -> leading words equal the alias
    if words[: len(alias_words)] == alias_words:
        return 0.92
    # Short headers such as "Test Result Status" containing the alias as a phrase
    if len(words) <= len(alias_words) + 2 and f" {alias} " in f" {header} ":
        return 0.85
    matcher = SequenceMatcher(None, header, alias)
    # Cheap upper bounds first: full ratio() is costly on wide sheets.
    if matcher.real_quick_ratio() < MATCH_THRESHOLD or matcher.quick_ratio() < MATCH_THRESHOLD:
        return 0.0
    return matcher.ratio()


def match_headers(
    raw_headers: Mapping[int, object],
    aliases: Mapping[str, tuple[str, ...]],
    threshold: float = MATCH_THRESHOLD,
) -> dict[str, int]:
    """Greedy one-to-one assignment of columns to canonical fields."""
    candidates: list[tuple[float, str, int]] = []
    normalized = {f: [normalize(a) for a in al] for f, al in aliases.items()}
    for col, raw in raw_headers.items():
        if not isinstance(raw, str):
            continue
        header = normalize(raw)
        if not header:
            continue
        for field, field_aliases in normalized.items():
            best = max(score_header(header, a) for a in field_aliases)
            if best >= threshold:
                candidates.append((best, field, col))
    # Highest score wins; ties prefer left-most column for determinism.
    candidates.sort(key=lambda c: (-c[0], c[2]))
    mapping: dict[str, int] = {}
    used_cols: set[int] = set()
    for _score, field, col in candidates:
        if field in mapping or col in used_cols:
            continue
        mapping[field] = col
        used_cols.add(col)
    return mapping


def is_executable_layout(mapping: Mapping[str, int]) -> bool:
    """A sheet is a test script if it has a status column plus step identity."""
    has_identity = "step_no" in mapping or "process_step" in mapping
    has_body = "steps" in mapping or "process_step" in mapping
    return "status" in mapping and has_identity and has_body


def find_header_row(
    ws: Worksheet,
    aliases: Mapping[str, tuple[str, ...]],
    scan_rows: int = 15,
) -> tuple[Optional[int], dict[str, int]]:
    """Return (row, mapping) of the best-scoring header row in the first rows."""
    best_row: Optional[int] = None
    best_map: dict[str, int] = {}
    max_col = min(ws.max_column, 60)
    for r in range(1, min(ws.max_row, scan_rows) + 1):
        raw = {c: ws.cell(row=r, column=c).value for c in range(1, max_col + 1)}
        mapping = match_headers(raw, aliases)
        if len(mapping) > len(best_map):
            best_row, best_map = r, mapping
    return best_row, best_map
