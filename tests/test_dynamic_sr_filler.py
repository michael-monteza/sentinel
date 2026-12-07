"""Dynamic Service Request filler: overrides, typed generation, cascades, schema drift."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Optional

import pytest

from app.runners.dynamic_sr_filler import (
    DEFAULT_TEXT, DynamicFormFiller, OverrideSet, date_value, load_overrides, norm_label,
)
from app.runners.form_driver import FieldInfo

BASE = "http://itsm.example.test/HEAT/Default.aspx"
TOMORROW = date.fromordinal(date.today().toordinal() + 1)


class FakeForm:
    """Scripted form: choosing Category=Hardware reveals two dependent mandatory fields."""

    def __init__(self, extra: Optional[list[FieldInfo]] = None, drop: tuple[str, ...] = ()):
        self.fields = [
            FieldInfo(key="1", label="Summary", type="text", required=True),
            FieldInfo(key="2", label="Description", type="textarea"),
            FieldInfo(key="3", label="Category", type="combo", required=True, options=["", "Hardware"]),
            FieldInfo(key="4", label="Needed By", type="date", required=True, placeholder="MM/DD/YYYY"),
            FieldInfo(key="5", label="Urgency", type="combo", options=["High", "Low"]),
            FieldInfo(key="6", label="I accept the policy", type="checkbox", required=True, value="false"),
            FieldInfo(key="7", label="Customer", type="text", required=True, value="Jane Requester"),
            FieldInfo(key="8", label="Attachment", type="text", required=True),
            FieldInfo(key="9", label="Qty", type="number", required=True),
            *(extra or []),
        ]
        self.fields = [f for f in self.fields if f.label not in drop]
        self.hidden = [FieldInfo(key="10", label="Laptop Model", type="combo", required=True),
                       FieldInfo(key="11", label="Asset Tag", type="text", required=True)]
        self.actions: list[tuple[str, str, str]] = []
        self.waits: list[int] = []
        self.fail_labels: set[str] = set()

    async def scan(self) -> list[FieldInfo]:
        return [f.model_copy() for f in self.fields]

    def _set(self, field: FieldInfo, value: str, kind: str) -> None:
        if field.label in self.fail_labels:
            raise LookupError("element detached")
        self.actions.append((kind, field.label, value))
        live = next(f for f in self.fields if f.key == field.key)
        live.value = value

    async def fill(self, field: FieldInfo, value: str) -> None:
        self._set(field, value, "fill")

    async def choose(self, field: FieldInfo, value: Optional[str]) -> str:
        pick = value or next((o for o in field.options if o.strip()), "Option A")
        self._set(field, pick, "choose")
        if field.label == "Category" and pick == "Hardware":
            self.fields += self.hidden                     # conditional cascade
        return pick

    async def check(self, field: FieldInfo, value: Optional[str] = None) -> str:
        self._set(field, "true", "check")
        return "checked"

    async def wait(self, ms: int) -> None:
        self.waits.append(ms)


def overrides(**fields: str) -> OverrideSet:
    return OverrideSet(fields={norm_label(k): v for k, v in fields.items()},
                       skip={norm_label("Attachment")})


def filler(form: FakeForm, tmp_path: Path, **kw) -> DynamicFormFiller:
    return DynamicFormFiller(form, "New Laptop", BASE, snapshots_dir=tmp_path,
                             overrides=kw.pop("ov", overrides(Urgency="Low", Summary="[AUTO-TEST] x")), **kw)


async def test_overrides_first_then_mandatory_by_type_with_cascade(tmp_path):
    form = FakeForm()
    report = await filler(form, tmp_path).fill()
    values = {label: value for _k, label, value in form.actions}
    assert values["Summary"] == "[AUTO-TEST] x"                       # override beats generator
    assert values["Urgency"] == "Low"                                 # optional, but overridden
    assert values["Category"] == "Hardware"                           # first non-empty option
    assert values["Needed By"] == TOMORROW.strftime("%m/%d/%Y")       # placeholder locale format
    assert values["I accept the policy"] == "true"
    assert values["Qty"] == "1"
    assert values["Laptop Model"] and values["Asset Tag"] == DEFAULT_TEXT   # revealed by cascade
    assert "Description" not in values and "Customer" not in values   # optional / prefilled
    assert "Attachment" not in values                                  # skip_fields
    assert form.waits and set(form.waits) == {500}                     # 500 ms after each choice
    assert report.passes >= 3 and {f.label for f in report.final_fields} >= {"Laptop Model", "Asset Tag"}
    sources = {f.label: f.source for f in report.filled}
    assert sources["Summary"] == "override" and sources["Qty"] == "generated"
    assert report.baseline_created and report.drift is None


async def test_each_field_is_applied_once_across_rescans(tmp_path):
    form = FakeForm()
    await filler(form, tmp_path).fill()
    labels = [label for _k, label, _v in form.actions]
    assert len(labels) == len(set(labels))


async def test_fill_errors_are_reported_not_raised(tmp_path):
    form = FakeForm()
    form.fail_labels = {"Qty"}
    report = await filler(form, tmp_path).fill()
    assert report.errors and report.errors[0].startswith("Qty:")
    assert "Qty" not in {f.label for f in report.filled}


async def test_schema_drift_detected_against_snapshot_and_snapshot_refreshed(tmp_path):
    await filler(FakeForm(), tmp_path).fill(api_params=["Model", "Justification"])
    alerts = []

    async def on_drift(drift):
        alerts.append(drift)
    changed = FakeForm(extra=[FieldInfo(key="20", label="Cost Center", type="text", required=True)],
                       drop=("Qty",))
    report = await filler(changed, tmp_path, on_drift=on_drift).fill(api_params=["Model", "Budget"])
    drift = report.drift
    assert drift.has_drift and alerts == [drift]
    assert drift.added == ["Cost Center"] and drift.removed == ["Qty"]
    assert drift.api_added == ["Budget"] and drift.api_removed == ["Justification"]
    snap = json.loads(Path(drift.snapshot_path).read_text())
    assert Path(drift.snapshot_path).name == "itsm_example_test_new_laptop.json"
    assert any(v["label"] == "Cost Center" for v in snap["fields"].values())
    again = await filler(changed, tmp_path, on_drift=on_drift).fill(api_params=["Model", "Budget"])
    assert not again.drift.has_drift and len(alerts) == 1            # snapshot was updated


async def test_required_flag_change_counts_as_drift(tmp_path):
    await filler(FakeForm(), tmp_path).fill()
    form = FakeForm()
    form.fields[1] = form.fields[1].model_copy(update={"required": True})   # Description now mandatory
    report = await filler(form, tmp_path).fill()
    assert report.drift.changed == ["Description"]


async def test_ui_only_run_keeps_stored_api_params(tmp_path):
    await filler(FakeForm(), tmp_path).fill(api_params=["Model"])
    report = await filler(FakeForm(), tmp_path).fill()               # no API credentials this time
    assert json.loads(Path(report.drift.snapshot_path).read_text())["api_params"] == ["Model"]


def test_load_overrides_precedence_and_case_insensitive_offering(tmp_path):
    cfg = tmp_path / "sr.json"
    cfg.write_text(json.dumps({
        "default": {"fields": {"Summary": "default", "Urgency": "Low"}},
        "offerings": {"new laptop": {"fields": {"Summary": "offering", "Model": "T14"}}},
        "generators": {"text": "[AUTO-TEST] {label}"}, "skip_fields": ["Attachments"]}))
    ov = load_overrides("New Laptop", cfg, runtime={"model": "X1"})
    assert ov.value_for("Summary:") == "offering" and ov.value_for("MODEL") == "X1"
    assert ov.value_for("Urgency") == "Low" and "attachments" in ov.skip
    assert load_overrides("Other", cfg).value_for("Model") is None
    assert load_overrides("x", tmp_path / "missing.json").fields == {}


def test_project_sr_overrides_file_is_valid():
    ov = load_overrides("Request for New User Account")
    assert ov.value_for("Summary").startswith("[AUTO-TEST]") and ov.value_for("First Name") == "Sentinel"
    assert ov.generators["date"] == "tomorrow"


@pytest.mark.parametrize("spec,placeholder,expected", [
    ("tomorrow", "", "2026-12-06"), ("today", "", "2026-12-05"), ("+3", "dd/mm/yyyy", "08/12/2026"),
    ("tomorrow", "MM/DD/YYYY", "12/06/2026"),
])
def test_date_value_formats(spec, placeholder, expected):
    assert date_value(spec, placeholder, today=date(2026, 12, 5)) == expected


# ---------------------------------------------------------------- real DOM scan (mock ExtJS form)
@pytest.mark.browser
async def test_playwright_driver_on_mock_extjs_form(tmp_path, chromium_page):
    from app.runners.form_driver import PlaywrightFormDriver
    page = chromium_page
    html = (Path(__file__).parent / "fixtures" / "mock_sr_form.html").read_text(encoding="utf-8")
    await page.set_content(html)
    driver = PlaywrightFormDriver(page, page.locator("[role='tabpanel']"), option_timeout_ms=2000)
    first = {f.label: f for f in await driver.scan()}
    assert "Laptop Model" not in first and "csrf" not in first             # hidden fields ignored
    assert first["Category"].type == "combo" and first["Category"].required
    assert first["Needed By"].type == "date" and first["Customer"].value == "Jane Requester"
    assert first["I accept the asset policy"].type == "checkbox" and not first["Urgency"].required
    report = await DynamicFormFiller(driver, "New Laptop", BASE, snapshots_dir=tmp_path,
                                     overrides=overrides(Urgency="Low")).fill()
    assert report.errors == []
    val = lambda sel: page.locator(sel).input_value()                      # noqa: E731
    assert await val("#ext-gen1041") == DEFAULT_TEXT
    assert await val("#ext-gen1043") == "Hardware"
    assert await val("#ext-gen1044") == "ThinkPad T14"                    # cascaded custom combo
    assert await val("#ext-gen1045") == TOMORROW.strftime("%m/%d/%Y")
    assert await val("#ext-gen1046") == "Low"
    assert await page.locator("#ext-gen1047").is_checked()
    assert await val("#ext-gen1048") == "Jane Requester"                  # prefilled kept
    assert await val("#ext-gen1049") == ""                                # optional untouched
