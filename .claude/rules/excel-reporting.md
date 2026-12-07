---
paths:
  - "app/core/excel_handler.py"
  - "tests/test_excel_handler.py"
---

# UAT Workbook Schema & Reporting Rules

## Source Workbook Structure (`NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx`)
Preserve exact worksheet names (including whitespace) when reading and cloning:
1. `Summary` (Module rollup table: `PASSED`, `FAILED`, `-`, `%`, `Remarks`, `Date Conducted`)
2. `Incident (Self-Service)` (5 steps)
3. `Incident (NSCServiceDesk)` (10 steps)
4. `Incident (ServiceDesk)` (10 steps)
5. `Service Request (NSCServiceDesk` (8 steps — note truncated sheet name)
6. ` Service Request (ResolverTechn` (7 steps — note leading space and truncated name)
7. `Service Request (Self-Service)` (5 steps)
8. `IT Asset Management` (6 steps)
9. `IT Asset - Discovery` (7 steps — Windows EPM desktop console; skip gracefully with `INFO` status when running on Linux)

## Export & Proof Embedding Rules
- Never overwrite the master template in place; write outputs to `artifacts/reports/Sentinel_UAT_Results_{run_id}.xlsx`.
- Locate each sheet's `Status` column dynamically by header matching (`Status` or `Status
(PASSED/
FAILED)`).
- Write `PASSED` or `FAILED` into the row's status cell, fill `Start Date` / `End Date`, and recalculate the bottom summary counters on each sheet as well as the `Summary` tab totals.
- Create/populate an `Evidence` sheet listing `Sheet`, `Step No.`, `Business Process Steps`, `Status`, `Timestamp`, and embed a scaled thumbnail (`width=320, height=180`) of each step's PNG screenshot using `openpyxl.drawing.image.Image`.
