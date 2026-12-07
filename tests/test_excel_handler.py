"""Unit tests for app.core.excel_handler (parse + export)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from io import BytesIO

import pytest
from openpyxl import load_workbook
from PIL import Image

from app.core.excel_evidence import HEADERS, make_thumbnail
from app.core.excel_handler import export_report, new_run_id, parse_workbook, report_path
from app.core.excel_headers import match_headers, merge_aliases, normalize
from app.core.excel_models import StepResult
from tests._helpers import BASELINE_SHEETS, PROFILE, T0, T1, res, sha


# ---------------------------------------------------------------- header matching
def test_normalize_collapses_newlines_and_punctuation():
    assert normalize("Status\n(PASSED/\nFAILED)") == "status passed failed"
    assert normalize("No.") == "no"
    assert normalize("Expected\nOutput") == "expected output"


def test_match_headers_is_one_to_one_and_fuzzy():
    raw = {1: "No.", 2: "Business Process Steps", 3: "Steps", 4: "Status\n(PASSED/\nFAILED)",
           5: "Expected Outptu", 6: "Start Date", 7: "End Date", 8: "Remarks"}
    mapping = match_headers(raw, merge_aliases())
    assert mapping == {"step_no": 1, "process_step": 2, "steps": 3, "status": 4,
                       "expected_output": 5, "start_date": 6, "end_date": 7}


# ---------------------------------------------------------------- baseline parsing
def test_baseline_preserves_exact_sheet_names_and_order(baseline_path):
    parsed = parse_workbook(baseline_path)
    assert [s.name for s in parsed.sheets] == list(BASELINE_SHEETS)
    assert parsed.sheet_names[0] == "Summary"
    assert " Service Request (ResolverTechn" in parsed.sheet_names  # leading space kept
    assert parsed.get(" Service Request (ResolverTechn").name.startswith(" ")


@pytest.mark.parametrize("name,count", BASELINE_SHEETS.items())
def test_baseline_step_counts(baseline_path, name, count):
    sheet = parse_workbook(baseline_path).get(name)
    assert len(sheet.steps) == count
    assert [s.step_no for s in sheet.steps] == list(range(1, count + 1))


def test_profile_sheet_names_match_workbook_exactly(baseline_path):
    assert list(PROFILE["sheet_runners"]) == [s.name for s in parse_workbook(baseline_path).sheets]


def test_baseline_skips_summary_rollup(baseline_path):
    parsed = parse_workbook(baseline_path)
    assert parsed.summary_sheet == "Summary"
    assert [s.name for s in parsed.skipped] == ["Summary"]
    assert parsed.total_steps == sum(BASELINE_SHEETS.values())


def test_baseline_detects_status_column_variants(baseline_path):
    parsed = parse_workbook(baseline_path)
    assert parsed.get("Incident (Self-Service)").status_column == 7       # G
    assert parsed.get("Incident (NSCServiceDesk)").status_column == 8     # H
    assert parsed.get("IT Asset Management").headers["status"] == "Status"
    assert parsed.get("Incident (Self-Service)").headers["status"].startswith("Status\n")


def test_baseline_step_fields_and_counters(baseline_path):
    parsed = parse_workbook(baseline_path)
    inc = parsed.get("Incident (Self-Service)")
    first = inc.steps[0]
    assert (first.row, first.process_step, first.module) == (2, "Login to Ivanti ITSM", "Incident")
    assert first.scenario == "Access to the Ivanti Neurons"
    assert first.expected_output
    assert inc.counter_cells == {"PASSED": "G7", "FAILED": "G8", "-": "G9"}
    assert parsed.get("IT Asset Management").counter_cells == {}
    assert parsed.get("IT Asset - Discovery").module is None  # no Module column
    assert "module" not in parsed.get("IT Asset - Discovery").columns
    assert parsed.get(" Service Request (ResolverTechn").steps[0].status == "Passed"


# ---------------------------------------------------------------- custom parsing
def test_custom_workbook_fuzzy_columns_and_skips(custom_workbook):
    parsed = parse_workbook(custom_workbook)
    assert [s.name for s in parsed.sheets] == ["  Login Flow  ", "Reporting"]
    skipped = {s.name: s.reason for s in parsed.skipped}
    assert set(skipped) == {"Cover Page", "Test Summary", "Regression", "Notes"}
    assert parsed.summary_sheet == "Test Summary"
    login = parsed.get("  Login Flow  ")
    assert login.header_row == 2
    assert login.columns["status"] == 9 and login.columns["tested_by"] == 6
    assert [s.step_no for s in login.steps] == ["TC-01", "TC-02", "TC-03"]
    assert login.counter_cells == {"PASSED": "I6", "FAILED": "I7"}
    rep = parsed.get("Reporting")
    assert rep.columns == {"status": 1, "step_no": 2, "process_step": 3,
                           "steps": 4, "expected_output": 5}
    assert [s.step_no for s in rep.steps] == [1, 2]


def test_custom_extra_aliases_unlock_sheet(custom_workbook):
    parsed = parse_workbook(custom_workbook, extra_aliases={"status": ["verdict"]})
    assert "Regression" in [s.name for s in parsed.sheets]


def test_rejects_non_xlsx(tmp_path):
    with pytest.raises(ValueError):
        parse_workbook(tmp_path / "plan.csv")


# ---------------------------------------------------------------- export: baseline
@pytest.fixture
def baseline_export(baseline_path, reports_dir, make_png):
    before = sha(baseline_path)
    results = [
        res("Incident (Self-Service)", 1, "PASSED", make_png("s1.png"), tested_by="sentinel"),
        res("Incident (Self-Service)", 2.0, "FAILED", make_png("s2.png", (1920, 1080), "red")),
        res("Incident (Self-Service)", "3", "SCHEMA_DRIFT", make_png("s3.png")),
        res(" Service Request (ResolverTechn", 1, "PASSED", make_png("r1.png")),
        res("Service Request (NSCServiceDesk", 1, "PASSED", None),
        res("IT Asset Management", 1, "PASSED", make_png("a1.png")),
        res("IT Asset - Discovery", 1, "INFO", None, message="Windows-only; skipped on Linux"),
        res("Incident (ServiceDesk)", 2, "FAILED", (res_missing := make_png("gone.png"))),
        res("No Such Sheet", 1, "PASSED"), res("Incident (Self-Service)", 99, "PASSED"),
    ]
    res_missing.unlink()
    out = export_report(baseline_path, results, "run_20261205_225000", reports_dir,
                        summary_aliases=PROFILE["excel"]["summary_aliases"],
                        run_date=date(2026, 12, 5))
    assert sha(baseline_path) == before, "master template must never be modified"
    return out


def test_export_path_and_sheet_names(baseline_export, baseline_path, reports_dir):
    assert baseline_export.output_path == reports_dir / "Sentinel_UAT_Results_run_20261205_225000.xlsx"
    wb = load_workbook(baseline_export.output_path)
    assert wb.sheetnames == load_workbook(baseline_path).sheetnames + ["Evidence"]
    assert sorted(baseline_export.unmatched_results) == ["Incident (Self-Service)#99", "No Such Sheet#1"]


def test_export_writes_status_dates_and_resets_stale(baseline_export):
    wb = load_workbook(baseline_export.output_path)
    inc = wb["Incident (Self-Service)"]
    assert [inc[f"G{r}"].value for r in range(2, 7)] == ["PASSED", "FAILED", "FAILED", "-", "-"]
    assert inc["D2"].value == T0 and inc["E2"].value == T1
    rt = wb[" Service Request (ResolverTechn"]
    assert rt["H2"].value == "PASSED" and rt["H3"].value == "-"  # template 'Passed' reset
    assert rt["D2"].value is None  # tested_by only written when supplied
    assert wb["IT Asset - Discovery"]["G2"].value == "-"   # INFO -> not run


def test_export_recalculates_sheet_counters(baseline_export):
    wb = load_workbook(baseline_export.output_path)
    inc = wb["Incident (Self-Service)"]
    assert (inc["G7"].value, inc["G8"].value, inc["G9"].value) == (1, 2, 2)
    totals = baseline_export.sheet_totals
    assert (totals["Incident (Self-Service)"].passed, totals["Incident (Self-Service)"].failed) == (1, 2)
    assert totals["Incident (ServiceDesk)"].failed == 1
    assert totals["Incident (ServiceDesk)"].not_run == 9


def test_export_recalculates_summary_tab(baseline_export):
    ws = load_workbook(baseline_export.output_path)["Summary"]
    row = {ws.cell(row=r, column=1).value: r for r in range(3, 10)}
    def counts(label):
        r = row[label]
        return tuple(ws.cell(row=r, column=c).value for c in (2, 3, 4))
    assert counts("Incident (Self-Service)") == (1, 2, 2)
    assert counts("Incident (SeviceDesk)") == (0, 1, 9)            # fuzzy -> Incident (ServiceDesk)
    assert counts("Service Request (ServiceDesk)") == (1, 0, 7)    # formula ref -> NSCServiceDesk
    assert counts("ITAM") == (1, 0, 5)                             # alias
    assert counts("EPM") == (0, 0, 7)
    assert counts("Total:") == (3, 3, 35)
    assert ws.cell(row=row["Incident (Self-Service)"], column=5).value == pytest.approx(1 / 3, abs=1e-4)
    assert ws.cell(row=row["Total:"], column=5).value == 0.5
    assert ws.cell(row=row["ITAM"], column=7).value.date() == date(2026, 12, 5)
    assert "IT Asset - Discovery" in baseline_export.summary_rows_updated


def test_export_evidence_sheet_and_thumbnails(baseline_export):
    ws = load_workbook(baseline_export.output_path)["Evidence"]
    assert tuple(c.value for c in ws[1]) == HEADERS
    assert baseline_export.evidence_rows == 8 == ws.max_row - 1
    assert baseline_export.thumbnails_embedded == 5 == len(ws._images)
    for img in ws._images:
        assert (img.width, img.height) == (320, 180)
        assert Image.open(BytesIO(img._data())).size == (320, 180)
    rows = {(ws.cell(row=r, column=1).value, ws.cell(row=r, column=2).value): r
            for r in range(2, ws.max_row + 1)}
    drift = rows[("Incident (Self-Service)", 3)]
    assert ws.cell(row=drift, column=4).value == "SCHEMA_DRIFT"
    info = rows[("IT Asset - Discovery", 1)]
    assert ws.cell(row=info, column=6).value.startswith("Windows-only")
    assert ws.cell(row=info, column=7).value == "(no screenshot)"
    assert ws.cell(row=rows[("Incident (ServiceDesk)", 2)], column=7).value.startswith("(missing)")
    assert ws.cell(row=rows[("Incident (Self-Service)", 1)], column=7).hyperlink is not None


def test_export_roundtrip_parse(baseline_export):
    parsed = parse_workbook(baseline_export.output_path)
    assert parsed.get("Incident (Self-Service)").steps[0].status == "PASSED"
    assert len(parsed.sheets) == len(BASELINE_SHEETS)  # Evidence tab is skipped


# ---------------------------------------------------------------- export: custom
def test_custom_export(custom_workbook, reports_dir, make_png):
    results = [res("  Login Flow  ", "tc-01", "PASSED", make_png("l1.png")),
               res("  Login Flow  ", "TC-02", "FAILED", make_png("l2.png"), tested_by="qa1"),
               res("Reporting", 2, "PASSED", make_png("p2.png", (800, 200)))]
    out = export_report(custom_workbook, results, "custom_1", reports_dir,
                        summary_aliases={"RPT": "Reporting"}, run_date=date(2026, 1, 2))
    wb = load_workbook(out.output_path)
    login = wb["  Login Flow  "]
    assert [login[f"I{r}"].value for r in (3, 4, 5)] == ["PASSED", "FAILED", "-"]
    assert login["F4"].value == "qa1" and login["G4"].value == T0 and login["H4"].value == T1
    assert (login["I6"].value, login["I7"].value) == (1, 1)
    assert [wb["Reporting"][f"A{r}"].value for r in (2, 3)] == ["-", "PASSED"]
    summ = wb["Test Summary"]
    assert [c.value for c in summ[4][:5]] == ["Login Flow", 1, 1, 1, 0.5]
    assert [c.value for c in summ[5][:5]] == ["RPT", 1, 0, 1, 1.0]
    assert [c.value for c in summ[6][:4]] == ["Regression", 0, 0, 0]   # untouched row
    assert [c.value for c in summ[7][:4]] == ["Grand Total", 2, 1, 2]
    assert out.thumbnails_embedded == 3 and out.unmatched_results == []


# ---------------------------------------------------------------- helpers / safety
def test_run_id_validation_and_generation(tmp_path):
    assert new_run_id(datetime(2026, 12, 5, 22, 50)) == "run_20261205_225000"
    for bad in ("../evil", "a/b", "", "run id"):
        with pytest.raises(ValueError):
            report_path(bad, tmp_path)


def test_thumbnail_handles_corrupt_png_and_tz_dates(tmp_path, baseline_path, reports_dir):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    assert make_thumbnail(bad) is None
    aware = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)
    out = export_report(baseline_path, [StepResult(sheet="IT Asset Management", step_no=1,
                        status="PASSED", started_at=aware, finished_at=aware,
                        screenshot_path=bad)], "tz_run", reports_dir)
    assert out.thumbnails_embedded == 0
    assert load_workbook(out.output_path)["IT Asset Management"]["E2"].value is not None
