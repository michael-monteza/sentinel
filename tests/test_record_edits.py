"""Regressions from run_20261206_220941 (incident 11198):
* status steps rewrote Summary / Urgency / Impact from sr_overrides.json defaults;
* the New Task window's Team list draws outside the window, so the filler never saw it;
* an unlabeled field coming and going raised SCHEMA_DRIFT 'removed: '."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.runners.dynamic_sr_filler import DynamicFormFiller, FieldInfo, OverrideSet
from app.runners.form_driver import PlaywrightFormDriver
from app.runners.sr_runner import fill_form

WINDOW = """<html><body>
<div id="win" class="x-window"><table><tr>
  <td class="x-frs-form-item-cell"><label for="s">Summary</label></td><td><span class="x-frs-required-icon">*</span></td>
  <td class="x-frs-form-item-cell"><input id="s" frsqa_fname="Subject" value="kept summary"></td></tr>
 <tr><td class="x-frs-form-item-cell"><label for="t">Team</label></td><td><span class="x-frs-required-icon">*</span></td>
  <td class="x-frs-form-item-cell"><div class="x-form-field-trigger-wrap"><input id="t" frsqa_fname="OwnerTeam">
   <img class="x-form-arrow-trigger" style="display:inline-block;width:16px;height:16px"></div></td></tr>
 <tr><td class="x-frs-form-item-cell"><label for="u">Urgency</label></td><td></td>
  <td class="x-frs-form-item-cell"><input id="u" frsqa_fname="Urgency" value="High"></td></tr></table></div>
<div class="x-combo-list" id="list" style="display:none"><div class="x-combo-list-item">Service Desk</div></div>
<script>
 const t = document.getElementById('t'), list = document.getElementById('list');
 t.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown') setTimeout(() => list.style.display = 'block', 600); });
 list.querySelector('.x-combo-list-item').onclick = () => { t.value = 'Service Desk'; list.style.display = 'none'; };
</script></body></html>"""


def ctx_for(page, tmp_path):
    overrides = tmp_path / "sr_overrides.json"
    overrides.write_text('{"default": {"fields": {"Summary": "DEFAULT SUMMARY", "Urgency": "Low"}}}')
    session = SimpleNamespace(run_id="run_x", base_url="http://heat.test/HEAT/", step_timeout_s=20,
                              sr_overrides_path=overrides, snapshots_dir=tmp_path)
    return SimpleNamespace(page=page, runner=SimpleNamespace(session=session, emit=None), state={},
                           run_id="run_x", step=SimpleNamespace(meta=None),
                           marker_subject=lambda kind: f"[AUTO-TEST] Sentinel run_x {kind}")


@pytest.mark.browser
async def test_window_fill_finds_list_outside_and_keeps_record_values(chromium_page, tmp_path):
    await chromium_page.set_content(WINDOW)
    report = await fill_form(ctx_for(chromium_page, tmp_path), "ticket_task", {},
                             scope=chromium_page.locator("#win"), track_drift=False, use_defaults=False)
    assert not report.errors
    assert await chromium_page.locator("#t").input_value() == "Service Desk"
    assert await chromium_page.locator("#s").input_value() == "kept summary"     # no default Summary
    assert await chromium_page.locator("#u").input_value() == "High"             # no default Urgency


def test_unlabeled_fields_never_count_as_drift(tmp_path):
    filler = DynamicFormFiller(PlaywrightFormDriver.__new__(PlaywrightFormDriver), "incident_new",
                               "http://heat.test/HEAT/", overrides=OverrideSet(), snapshots_dir=tmp_path)
    named = FieldInfo(key="a", label="Summary", type="text")
    blank = FieldInfo(key="b", label="", type="combo")
    filler.compare_snapshot([named, blank, blank])
    drift, _ = filler.compare_snapshot([named])
    assert not drift.has_drift


@pytest.mark.browser
async def test_dirty_task_row_is_not_a_saved_task(chromium_page):
    """run_20261206_220941: the TASK grid showed our row with x-grid3-dirty-row while nothing was stored."""
    from app.runners.record_actions import _saved_task_row
    row = '<div class="x-grid3-row %s">11145 [AUTO-TEST] Sentinel run_x task Logged</div>'
    await chromium_page.set_content(row % "x-grid3-dirty-row")
    assert not await _saved_task_row(chromium_page, "[AUTO-TEST] Sentinel run_x task", 1000)
    await chromium_page.set_content(row % "")
    assert await _saved_task_row(chromium_page, "[AUTO-TEST] Sentinel run_x task", 1000)
