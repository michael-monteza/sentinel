"""Build the ``Evidence`` worksheet with embedded PNG proof thumbnails."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Optional

from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.workbook import Workbook
from PIL import Image as PILImage, ImageOps, UnidentifiedImageError

log = logging.getLogger(__name__)

EVIDENCE_SHEET = "Evidence"
THUMB_WIDTH = 320
THUMB_HEIGHT = 180
HEADERS = ("Sheet", "Step No.", "Business Process Steps", "Status",
           "Timestamp", "Message", "Proof File", "Screenshot")
_WIDTHS = (32, 9, 42, 14, 20, 48, 24, 46)  # last column fits a 320px thumbnail
_FILLS = {
    "PASSED": PatternFill("solid", fgColor="C6EFCE"),
    "FAILED": PatternFill("solid", fgColor="FFC7CE"),
    "SCHEMA_DRIFT": PatternFill("solid", fgColor="FFEB9C"),
    "INFO": PatternFill("solid", fgColor="DDEBF7"),
    "SKIPPED": PatternFill("solid", fgColor="EDEDED"),
}
_HEADER_FILL = PatternFill("solid", fgColor="1F4E78")


@dataclass
class EvidenceEntry:
    sheet: str
    step_no: object
    process_step: str
    status: str
    timestamp: Optional[datetime]
    message: str = ""
    screenshot_path: Optional[Path] = None


def make_thumbnail(path: Path, width: int = THUMB_WIDTH, height: int = THUMB_HEIGHT) -> Optional[XLImage]:
    """Scale a (possibly very tall full-page) PNG into a top-anchored width x height thumbnail."""
    try:
        with PILImage.open(path) as src:
            src = src.convert("RGB")
            thumb = ImageOps.fit(src, (width, height), PILImage.LANCZOS, centering=(0.5, 0.0))
    except (OSError, UnidentifiedImageError) as exc:
        log.warning("Cannot build thumbnail for %s: %s", path, exc)
        return None
    buf = BytesIO()
    thumb.save(buf, format="PNG", optimize=True)
    buf.seek(0)
    img = XLImage(buf)
    img.width, img.height = width, height
    return img


def to_excel_datetime(value: Optional[datetime]) -> Optional[datetime]:
    """openpyxl rejects tz-aware datetimes: convert to local naive time."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone().replace(tzinfo=None)


def build_evidence_sheet(wb: Workbook, entries: list[EvidenceEntry]) -> int:
    """(Re)create the Evidence sheet. Returns the number of embedded thumbnails."""
    if EVIDENCE_SHEET in wb.sheetnames:
        del wb[EVIDENCE_SHEET]
    ws = wb.create_sheet(EVIDENCE_SHEET)
    for col, (title, width) in enumerate(zip(HEADERS, _WIDTHS), start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
    shot_col = len(HEADERS)
    embedded = 0
    wrap = Alignment(wrap_text=True, vertical="top")
    for row, entry in enumerate(entries, start=2):
        values = (entry.sheet, entry.step_no, entry.process_step, entry.status,
                  to_excel_datetime(entry.timestamp), entry.message)
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=value)
            cell.alignment = wrap
        ws.cell(row=row, column=5).number_format = "yyyy-mm-dd hh:mm:ss"
        status_cell = ws.cell(row=row, column=4)
        status_cell.font = Font(bold=True)
        if entry.status in _FILLS:
            status_cell.fill = _FILLS[entry.status]
        _fill_proof(ws, row, entry, shot_col)
        shot = entry.screenshot_path
        img = make_thumbnail(shot) if shot and Path(shot).is_file() else None
        if img is not None:
            ws.add_image(img, f"{get_column_letter(shot_col)}{row}")
            ws.row_dimensions[row].height = THUMB_HEIGHT * 0.75 + 4  # px -> points
            embedded += 1
    return embedded


def _fill_proof(ws, row: int, entry: EvidenceEntry, shot_col: int) -> None:
    proof = ws.cell(row=row, column=shot_col - 1)
    path = entry.screenshot_path
    if path is None:
        proof.value = "(no screenshot)"
    elif not Path(path).is_file():
        proof.value = f"(missing) {Path(path).name}"
    else:
        proof.value = Path(path).name
        proof.hyperlink = Path(path).resolve().as_uri()
        proof.font = Font(color="0563C1", underline="single")
    proof.alignment = Alignment(wrap_text=True, vertical="top")
