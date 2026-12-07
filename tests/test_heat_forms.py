"""HEAT record form flow from run_20261206_210402_8720.

That run filled nothing (the form is in an iframe), Ivanti rejected the Save with a validation
window, yet 'incident created' PASSED and later steps edited someone else's ticket. Markup here
mirrors the captured DOM: frsqa_fname inputs, required icon in a sibling cell, rich-text iframe,
.x-window pop-ups, and the 'Incident: New Record' tab renamed on a real save.
"""
from __future__ import annotations

import json

import pytest

from app.runners.form_driver import PlaywrightFormDriver
from app.runners.heat_forms import answer_dialogs, fill_required_rich_text, form_frame, saved_record_number

pytestmark = pytest.mark.browser

ROW = ('<tr><td><label for="{id}">{label}</label></td><td><table><tr><td>{star}</td>'
       '<td class="x-frs-form-item-cell"><div class="x-form-field-wrap x-form-field-trigger-wrap">{ctl}</div>'
       '</td></tr></table></td></tr>')
STAR = '<div class="x-frs-required-icon-valign"><span class="x-frs-required-icon">*</span></div>'
FORM = ("<html><body><div>Incident: 11188 (Active)</div><button id='save'>Save</button><table>"
        + ROW.format(id="s", label="Summary", star=STAR,
                     ctl='<input id="s" frsqa_fname="Subject" class="x-frs-form-text x-frs-id-Subject">')
        + ROW.format(id="src", label="Source", star="",
                     ctl='<input id="src" frsqa_fname="Source" class="x-frs-form-text x-frs-id-Source">')
        + ROW.format(id="d", label="Description", star=STAR, ctl='<iframe id="rte" style="width:300px;height:80px"></iframe>')
        + """</table>
  <div class="x-window" id="w" style="display:none;position:absolute;top:10px;left:10px;width:300px">
    <span class="x-window-header-text" id="wt"></span><div id="wm"></div><textarea id="wa" style="display:none"></textarea>
    <table class="x-btn"><tr><td><button id="ok">OK</button></td></tr></table></div>
  <script>
    const d = document.getElementById('rte').contentDocument; d.open(); d.write('<body></body>'); d.close();
    d.designMode = 'on';
    const win = (title, msg, prompt) => { wt.textContent = title; wm.textContent = msg;
      wa.style.display = prompt ? '' : 'none'; w.style.display = ''; };
    ok.onclick = () => { w.style.display = 'none';
      if (wa.style.display === '' && wa.value) parent.document.getElementById('t').textContent = 'Incident: 11188'; };
    save.onclick = () => {
      const missing = [];
      if (!s.value) missing.push('Summary: Field value may not be empty');
      if (!d.body.innerText.trim()) missing.push('Description: Field value may not be empty');
      if (missing.length) return win('Information',
        'The following information does not satisfy validation constraints: ' + missing.join(' '));
      win('Enter...', 'Enter Notes for Customer', true);   // HEAT prompt, answered with a note
    };
  </script></body></html>""")
SHELL = """<html><body><ul><li><a class="x-tab-right" id="t">Incident: New Record</a></li></ul>
  <iframe id="rec" style="width:1200px;height:600px"></iframe>
  <script>document.getElementById('rec').srcdoc = %s;</script></body></html>"""


@pytest.fixture
async def heat(chromium_page):
    await chromium_page.set_content(SHELL % json.dumps(FORM).replace("</", "<\\/"))
    await chromium_page.wait_for_timeout(400)
    return chromium_page


async def test_form_is_found_in_its_iframe_with_heat_required_markers(heat):
    frame = await form_frame(heat)
    assert frame is not None and frame != heat.main_frame
    fields = {f.label: f for f in await PlaywrightFormDriver(heat, frame.locator("body")).scan()}
    assert fields["Summary"].required and not fields["Source"].required


async def test_rejected_save_fails_with_ivantis_message_and_no_record_number(heat):
    frame = await form_frame(heat)
    await frame.locator("#save").click()
    with pytest.raises(AssertionError, match="rejected the save.*Summary: Field value may not be empty"):
        await answer_dialogs(heat, "note", wait_ms=200)
    assert await saved_record_number(heat, timeout_ms=500) is None      # header shows 11188, tab doesn't


async def test_filled_form_saves_answers_the_notes_prompt_and_reports_the_number(heat):
    frame = await form_frame(heat)
    await frame.locator("#s").fill("[AUTO-TEST] Sentinel run_x incident")
    assert await fill_required_rich_text(frame, "[AUTO-TEST] description") == 1
    await frame.locator("#save").click()
    answered = await answer_dialogs(heat, "[AUTO-TEST] note", wait_ms=200)
    assert answered and "Enter Notes for Customer" in answered[0]
    assert await saved_record_number(heat) == ("Incident", "11188")
