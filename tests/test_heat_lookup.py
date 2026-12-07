"""Customer lookup + 'Find Contact' window (run_20261206_212728: step 3 timed out waiting for a
dropdown list under the Customer lookup while HEAT showed its search window)."""
from __future__ import annotations

import asyncio

import pytest

from app.runners.dynamic_sr_filler import DynamicFormFiller, OverrideSet
from app.runners.form_driver import PlaywrightFormDriver
from app.runners.heat_lookup import signed_in_name

pytestmark = pytest.mark.browser

PAGE = """<html><body>
<div class="card"><div>Heat Admin</div><div class="x-role-label">Administrator</div></div>
<table><tr>
 <td class="x-frs-form-item-cell"><label for="c">Customer</label></td><td><span class="x-frs-required-icon">*</span></td>
 <td class="x-frs-form-item-cell"><div class="x-form-field-trigger-wrap"><input id="c" class="x-frs-id-ProfileLink">
   <img class="x-icon-magnifier" style="display:inline-block;width:16px;height:16px"></div></td></tr>
<tr><td class="x-frs-form-item-cell"><label for="u">Urgency</label></td><td></td>
 <td class="x-frs-form-item-cell"><div class="x-form-field-trigger-wrap"><input id="u">
   <img class="x-form-arrow-trigger" style="display:inline-block;width:16px;height:16px"></div></td></tr></table>
<div id="win" class="x-link-search-advanced-window" style="display:none"><div class="x-link-search-advanced-window-header"><span class="x-link-search-advanced-window-header-text">Find Contact</span></div>
 <div class="x-grid3-row"><div class="x-grid3-cell-inner">Aaron A Green</div><div class="x-grid3-cell-inner">AGreen</div></div>
 <div class="x-grid3-row"><div class="x-grid3-cell-inner">Heat Admin</div><div class="x-grid3-cell-inner">HAdmin</div></div>
 <a class="x-link-search-add-field" href="#">Cancel</a> <a class="x-link-search" href="#">Use Selected Contact</a></div>
<script>
 let sel = null; const c = document.getElementById('c'), w = document.getElementById('win');
 c.addEventListener('blur', () => { if (c.value) w.style.display = 'block'; });   // never resolves by typing
 document.querySelector('.x-icon-magnifier').onclick = () => { w.style.display = 'block'; };
 document.querySelectorAll('.x-grid3-row').forEach(r => r.addEventListener('click', () => sel = r));
 w.querySelector('.x-link-search').onclick = (e) => { e.preventDefault();
   c.value = sel.querySelector('.x-grid3-cell-inner').textContent; w.style.display = 'none'; };
 w.querySelector('.x-link-search-add-field').onclick = (e) => { e.preventDefault(); c.value = ''; w.style.display = 'none'; };
</script></body></html>"""


def filler(page, tmp_path, fields):
    return DynamicFormFiller(PlaywrightFormDriver(page), "lookup_test", "http://heat.test/HEAT/",
                             overrides=OverrideSet(fields=fields), snapshots_dir=tmp_path)


async def test_scan_tells_lookup_from_dropdown(chromium_page):
    await chromium_page.set_content(PAGE)
    types = {f.label: f.type for f in await PlaywrightFormDriver(chromium_page).scan()}
    assert types == {"Customer": "lookup", "Urgency": "combo"}


async def test_customer_picked_from_find_contact_window(chromium_page, tmp_path):
    await chromium_page.set_content(PAGE)
    report = await filler(chromium_page, tmp_path, {"customer": "Heat Admin", "urgency": ""}).fill()
    assert not [e for e in report.errors if e.startswith("Customer")]
    assert await chromium_page.locator("#c").input_value() == "Heat Admin"
    assert not await chromium_page.locator("#win").is_visible()


async def test_unknown_customer_cancels_and_fails(chromium_page, tmp_path):
    await chromium_page.set_content(PAGE)
    report = await filler(chromium_page, tmp_path, {"customer": "Nobody Here"}).fill()
    assert any("no row for 'Nobody Here'" in e for e in report.errors)
    assert not await chromium_page.locator("#win").is_visible()


async def test_signed_in_name_from_header(chromium_page):
    await chromium_page.set_content(PAGE)
    assert await signed_in_name(chromium_page) == "Heat Admin"


async def test_late_find_contact_window_is_waited_for(chromium_page, tmp_path):
    """SIT drew the Find Contact window more than 8 s after leaving the field."""
    await chromium_page.set_content(PAGE.replace("w.style.display = 'block'; });   // never",
                                                 "setTimeout(() => w.style.display = 'block', 4000); });   // never"))
    report = await filler(chromium_page, tmp_path, {"customer": "Heat Admin"}).fill()
    assert await chromium_page.locator("#c").input_value() == "Heat Admin", report.errors


async def test_resolved_lookup_does_not_wait_for_a_window(chromium_page, tmp_path):
    resolving = PAGE.replace(
        "if (c.value) w.style.display = 'block'; });",
        "if (c.value) document.getElementById('o').value = 'Accounting'; });").replace(
        "<table>", "<input id='o' frsqa_fname='OrganizationUnitID' style='display:none'><table>")
    await chromium_page.set_content(resolving.replace('<input id="c" ', '<input id="c" frsqa_fname="ProfileLink" '))
    started = asyncio.get_running_loop().time()
    await filler(chromium_page, tmp_path, {"customer": "Agents Manager"}).fill()
    assert asyncio.get_running_loop().time() - started < 5
    assert await chromium_page.locator("#c").input_value() == "Agents Manager"


LINK_PAGE = """<html><body><span>Asset</span> <a href="#" id="lk">LINK</a> <a href="#">Link Customer's Asset</a>
<div id="lw" class="x-window" style="display:none"><span class="x-window-header-text"></span>
 <div class="x-search-panel-body">%s</div>
 <button id="sel">Select</button> <button id="can">Cancel</button></div>
<div id="linked"></div>
<script>
 const lw = document.getElementById('lw'); let sel = null;
 document.getElementById('lk').onclick = (e) => { e.preventDefault(); setTimeout(() => lw.style.display = 'block', 1500); };
 document.querySelectorAll('.x-grid3-row').forEach(r => r.addEventListener('click', () => sel = r));
 document.getElementById('sel').onclick = () => { document.getElementById('linked').textContent = sel ? sel.innerText : ''; lw.style.display = 'none'; };
 document.getElementById('can').onclick = () => { lw.style.display = 'none'; };
</script></body></html>"""
ROW = '<div class="x-grid3-row"><div class="x-grid3-cell-inner">Computer</div><div class="x-grid3-cell-inner">%s</div></div>'


async def test_asset_link_window_selects_the_named_ci(chromium_page):
    from app.runners.heat_lookup import open_link_dialog, pick_in_window, search_window
    await chromium_page.set_content(LINK_PAGE % (ROW % "PC-OTHER" + ROW % "[AUTO-TEST] ci"))
    assert await open_link_dialog(chromium_page)          # exact LINK, not "Link Customer's Asset"
    win = await search_window(chromium_page, 5000)
    assert await pick_in_window(chromium_page, win, "[AUTO-TEST] ci") == "[AUTO-TEST] ci"
    assert "[AUTO-TEST] ci" in await chromium_page.locator("#linked").inner_text()


async def test_empty_link_window_is_cancelled_with_a_reason(chromium_page):
    from app.runners.heat_lookup import open_link_dialog, pick_in_window, search_window
    await chromium_page.set_content(LINK_PAGE % "")
    await open_link_dialog(chromium_page)
    win = await search_window(chromium_page, 5000)
    with pytest.raises(LookupError, match="no rows"):
        await pick_in_window(chromium_page, win, None)
    assert not await chromium_page.locator("#lw").is_visible()


WIDEN_PAGE = """<html><body><a href="#" id="lk">LINK</a>
<div id="lw" class="x-window" style="display:none"><div class="x-search-panel-body"><table>
 <tr class="x-search-condition" id="c9"><td id="c9_field"><div class="x-form-field-trigger-wrap">
   <input id="fld" class="x-form-text" value="ivnt_AssetService"><img class="x-form-trigger" id="fldt"></div></td>
  <td id="c9_condition"><div class="x-form-field-trigger-wrap">
   <input id="op" class="x-form-text x-trigger-noedit" value="Equal to" readonly><img class="x-form-trigger" id="opt"></div></td>
  <td id="c9_field_value"><div class="x-form-field-trigger-wrap"><input value="P1"><img class="x-form-trigger"></div></td>
  <td id="c9_remove"><table class="x-btn x-item-disabled"><tr><td>
   <button class="x-btn-text x-icon-item-remove" disabled>&nbsp;</button></td></tr></table></td></tr></table>
  <button class="x-btn-text" id="go">Search</button><div id="grid"></div>
  <input class="x-tbar-page-size x-trigger-noedit" value="15"></div>
 <button id="sel">Select</button> <button id="can">Cancel</button></div>
<div class="x-combo-list" id="flds" style="display:none"><div class="x-combo-list-item">ivnt_AssetService</div></div>
<div class="x-combo-list" id="ops" style="display:none"><div class="x-combo-list-item">Equal to</div>
  <div class="x-combo-list-item">Is Not Empty</div></div>
<div id="linked"></div>
<script>
 const lw = document.getElementById('lw'), op = document.getElementById('op'), ops = document.getElementById('ops');
 const fld = document.getElementById('fld'), flds = document.getElementById('flds');
 let sel = null;
 document.getElementById('lk').onclick = (e) => { e.preventDefault(); lw.style.display = 'block'; };
 document.getElementById('fldt').onclick = () => { flds.style.display = 'block'; };
 fld.oninput = () => { flds.innerHTML = '<div class="x-combo-list-item">Name</div><div class="x-combo-list-item">NameSpace</div>';
   flds.style.display = 'block'; flds.querySelectorAll('.x-combo-list-item').forEach(i => i.onclick = () => {
     fld.value = i.textContent; flds.style.display = 'none'; }); };   // 'name' is only offered once typed
 document.getElementById('opt').onclick = () => { ops.style.display = 'block'; };
 ops.querySelectorAll('.x-combo-list-item').forEach(i => i.onclick = () => { op.value = i.textContent; ops.style.display = 'none'; });
 document.getElementById('go').onclick = () => { if (fld.value !== 'Name' || op.value !== 'Is Not Empty') return;
   setTimeout(() => { document.getElementById('grid').innerHTML =
     '<div class="x-grid3-row"><div class="x-grid3-cell-inner">Computer</div><div class="x-grid3-cell-inner">PC-0001</div></div>';
     document.querySelector('#grid .x-grid3-row').onclick = (ev) => { sel = ev.currentTarget; }; }, 800); };
 document.getElementById('sel').onclick = () => { document.getElementById('linked').textContent = sel ? sel.innerText : '';
   if (sel) lw.style.display = 'none'; };
 document.getElementById('can').onclick = () => { lw.style.display = 'none'; };
</script></body></html>"""


async def test_empty_saved_search_is_widened_before_picking(chromium_page):
    """SIT's Asset LINK opens on 'CI / ivnt_AssetService = P1' with no rows (inspection 20261206_214315)."""
    from app.runners.heat_lookup import open_link_dialog, pick_in_window, search_window
    await chromium_page.set_content(WIDEN_PAGE)
    await open_link_dialog(chromium_page)
    win = await search_window(chromium_page, 5000)
    assert await pick_in_window(chromium_page, win, None) == "Computer / PC-0001"
    assert "PC-0001" in await chromium_page.locator("#linked").inner_text()


async def test_failed_step_leaves_no_window_open(chromium_page):
    """run_20261206_224122: a timed-out LINK window stayed over the next step (Create Task)."""
    from app.runners.heat_forms import dismiss_windows
    await chromium_page.set_content(WIDEN_PAGE)
    await chromium_page.click("#lk")
    assert await chromium_page.locator("#lw").is_visible()
    assert await dismiss_windows(chromium_page) == 1
    assert not await chromium_page.locator("#lw").is_visible()


async def test_window_reset_after_select_is_closed_and_record_checked(chromium_page):
    """run_20261207_084228: after Select, SIT's Asset window stayed up showing its default (empty)
    search. The pick is taken as made, the window closed; the step then checks the record."""
    from app.runners.heat_forms import shown_on_record
    from app.runners.heat_lookup import open_link_dialog, pick_in_window, search_window
    page = (LINK_PAGE % (ROW % "WS-00500")).replace('<div id="linked"></div>', '<span id="linked"></span>')
    page = page.replace("document.getElementById('linked').textContent = sel ? sel.innerText : ''; lw.style.display = 'none'; };",
                        "document.getElementById('linked').textContent = sel ? sel.innerText : '';"
                        " lw.querySelector('.x-search-panel-body').innerHTML = ''; };")
    await chromium_page.set_content(page)
    await open_link_dialog(chromium_page)
    win = await search_window(chromium_page, 5000)
    assert await pick_in_window(chromium_page, win, None) == "Computer / WS-00500"
    assert not await chromium_page.locator("#lw").is_visible()
    assert await shown_on_record(chromium_page, "WS-00500", 1000)
    assert not await shown_on_record(chromium_page, "WS-99999", 1000)


async def test_link_search_uses_name_is_not_empty_and_reports_each_stage(chromium_page):
    """run_20261207_122804: the only criterion's remove button is disabled; the step timed out at
    60 s with no word. As the SIT admin does it: field 'name', operator 'Is Not Empty', Search."""
    from app.runners.heat_lookup import open_link_dialog, pick_in_window, search_window
    await chromium_page.set_content(WIDEN_PAGE)
    await open_link_dialog(chromium_page)
    win = await search_window(chromium_page, 5000)
    notes: list[str] = []

    async def note(msg: str) -> None:
        notes.append(msg)
    assert await pick_in_window(chromium_page, win, None, note=note) == "Computer / PC-0001"
    assert "PC-0001" in await chromium_page.locator("#linked").inner_text()
    assert await chromium_page.locator("#fld").input_value() == "Name"
    text = " | ".join(notes)
    assert "open, 0 row(s)" in text and "name Is Not Empty: 1 row(s)" in text and "selected" in text
