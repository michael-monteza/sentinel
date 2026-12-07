---
paths:
  - "app/core/excel_handler.py"
  - "tests/test_excel_handler.py"
---

# Flexible UAT Workbook Schema & Reporting Rules

## Schema-Agnostic Workbook Parsing
- Do **not** hardcode sheet names or fixed column letters (`G2`, `G3`, etc.). Use `NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx` as the reference structure, but support **any** uploaded `.xlsx` UAT workbook dynamically.
- **Sheet Detection:** Inspect all worksheets in the uploaded `.xlsx` file. Treat any sheet containing a header row with test case columns (`Step`/`No.`, `Scenario`/`Business Process Steps`, `Steps`, `Expected Output`, `Status`) as an executable test suite, while recognizing `Summary` (or rollup sheets) automatically.
- **Fuzzy Header Mapping:** Locate columns dynamically per sheet by matching normalized header text:
  - Step ID: `no`, `no.`, `step #`, `id`, `test case id`
  - Title/Process: `business process steps`, `test case`, `title`, `process`
  - Scenario: `scenario`, `description`
  - Instructions: `steps`, `test steps`, `action`
  - Expected Result: `expected output`, `expected result`, `expected`
  - Status Output: `status`, `status (passed/failed)`, `result`
  - Dates/Tester: `start date`, `end date`, `tested by`, `remarks`

## Export & Proof Embedding Rules
- Never overwrite the uploaded template in place; write outputs to `artifacts/reports/Sentinel_UAT_Results_{run_id}.xlsx`.
- Preserve all original formatting, formulas, and worksheet names of the uploaded workbook.
- Write `PASSED` or `FAILED` into each row's detected `Status` cell, populate `Start Date` / `End Date`, and recalculate any bottom summary rows or `Summary` rollup tabs if present.
- Create/populate an `Evidence` sheet listing `Sheet`, `Step No.`, `Business Process Steps`, `Status`, `Timestamp`, and embed a scaled thumbnail (`width=320, height=180`) of each step's PNG screenshot using `openpyxl.drawing.image.Image`.
