"""New Incident form filled only after Ivanti has drawn it (runs 20261206_2115..2118).

Sentinel looked for the form right after clicking New, found none, scanned the outer page and
saved an empty record ('Customer / Summary / Description may not be empty'). Here the New Record
tab and its form appear 1.5 s after the click, like on the live server.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.runners.sr_runner import fill_form
from tests.test_heat_forms import FORM

pytestmark = pytest.mark.browser

SHELL = """<html><body><ul><li><a class="x-tab-right" id="t">Incident Saved Search: All Active Incidents</a></li></ul>
  <iframe id="rec" style="width:1200px;height:600px"></iframe>
  <script>setTimeout(() => { document.getElementById('t').textContent = 'Incident: New Record';
    document.getElementById('rec').srcdoc = %s; }, 1500);</script></body></html>"""


def ctx_for(page, tmp_path):
    session = SimpleNamespace(run_id="run_x", base_url="http://heat.test/HEAT/", step_timeout_s=20,
                              sr_overrides_path=tmp_path / "none.json", snapshots_dir=tmp_path)
    runner = SimpleNamespace(session=session, emit=None)
    return SimpleNamespace(page=page, runner=runner, state={}, run_id="run_x",
                           step=SimpleNamespace(meta=None),
                           marker_subject=lambda kind: f"[AUTO-TEST] Sentinel run_x {kind}")


async def test_fill_waits_for_the_late_new_record_form(chromium_page, tmp_path):
    await chromium_page.set_content(SHELL % json.dumps(FORM).replace("</", "<\\/"))
    subject = "[AUTO-TEST] Sentinel run_x incident"
    report = await fill_form(ctx_for(chromium_page, tmp_path), "incident_new", {"Summary": subject},
                             new_record=True)
    form = chromium_page.frames[1]
    assert await form.locator("#s").input_value() == subject
    assert "description" in await form.evaluate("() => document.getElementById('rte').contentDocument.body.innerText")
    assert any(f.label == "Summary" for f in report.final_fields)


async def test_no_form_fails_instead_of_saving_an_empty_record(chromium_page, tmp_path):
    await chromium_page.set_content("<html><body><a class='x-tab-right'>Home</a></body></html>")
    ctx = ctx_for(chromium_page, tmp_path)
    ctx.runner.session.step_timeout_s = 2                       # wait budget 0.8 s
    with pytest.raises(LookupError, match="showed no fields"):
        await fill_form(ctx, "incident_new", {"Summary": "x"}, new_record=True)
