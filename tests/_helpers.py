"""Constants and builders shared by the Excel handler tests."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from app.core.excel_handler import PROJECT_ROOT
from app.core.excel_models import StepResult

PROFILE = json.loads((PROJECT_ROOT / "config/profiles/default_ivanti.json").read_text())
BASELINE_SHEETS = {
    "Incident (Self-Service)": 5, "Incident (NSCServiceDesk)": 10,
    "Incident (ServiceDesk)": 10, "Service Request (NSCServiceDesk": 8,
    " Service Request (ResolverTechn": 7, "Service Request (Self-Service)": 5,
    "IT Asset Management": 6, "IT Asset - Discovery": 7,
}
T0 = datetime(2026, 12, 5, 22, 50, 0)
T1 = datetime(2026, 12, 5, 22, 50, 12)


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def res(sheet, step, status, shot=None, **kw) -> StepResult:
    return StepResult(sheet=sheet, step_no=step, status=status, started_at=T0,
                      finished_at=T1, screenshot_path=shot, **kw)
