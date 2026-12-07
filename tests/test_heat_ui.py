"""HEAT behaviour seen in live page captures: late toolbars, validated Status lists, top tabs,
record child tabs with counts, the role label. Markup mirrors run_20261206_204719_1738."""
from __future__ import annotations

import json
import re

import pytest

from app.runners.heat_ui import active_role, choose_in_list, count_tab, field_by_name, open_tab
from app.runners.ui_helpers import click_text, find_clickable

pytestmark = pytest.mark.browser

RECORD = """<html><body>
  <table class="x-btn"><tr><td><button class="x-btn-text" id="late" style="display:none">New</button></td></tr></table>
  <table class="x-btn"><tr><td><button class="x-btn-text">+Task</button></td></tr></table>
  <label>Status</label><input class="x-frs-form-text x-frs-id-Status" value="Active">
  <div class="x-combo-list" id="list" style="display:none"></div>
  <a class="x-flex-tab-right">Task (0)</a> <a class="x-flex-tab-right">Configuration Item (2)</a>
  <script>
    setTimeout(() => document.getElementById('late').style.display = '', 1500);
    const OFFERED = ['Active', 'Logged', 'On Hold', 'Resolved', 'Closed'];
    const input = document.querySelector('.x-frs-id-Status'), list = document.getElementById('list');
    input.addEventListener('keydown', (e) => { if (e.key !== 'ArrowDown') return;
      list.innerHTML = OFFERED.map(o => '<div class="x-combo-list-item">' + o + '</div>').join('');
      list.style.display = ''; });
    list.addEventListener('click', (e) => { input.value = e.target.textContent; list.style.display = 'none'; });
  </script></body></html>"""
SHELL = """<html><body>
  <table class="x-btn"><tr><td><button class="x-btn-text">CI</button></td></tr></table>
  <a class="x-tab-right" onclick="window.picked=this.textContent">Incident Saved Search: All Active Incidents</a>
  <a class="x-tab-right" onclick="window.picked=this.textContent">Incident: 11186</a>
  <table class="x-btn x-role-label x-item-disabled"><tr><td><button>Administrator</button></td></tr></table>
  <iframe id="rec" style="width:1200px;height:500px"></iframe>
  <script>document.getElementById('rec').srcdoc = %s;</script></body></html>"""


@pytest.fixture
async def heat(chromium_page):
    await chromium_page.set_content(SHELL % json.dumps(RECORD).replace("</", "<\\/"))
    await chromium_page.wait_for_timeout(300)
    return chromium_page


async def test_click_waits_for_a_toolbar_drawn_late_in_an_iframe(heat):
    assert await find_clickable(heat, re.compile("^New$")) is None      # not drawn yet
    await click_text(heat, re.compile("^New$"), timeout_ms=5000)        # appears after 1.5 s


async def test_status_picks_first_offered_value_and_confirms_the_field(heat):
    status = await field_by_name(heat, "Status")
    picked = await choose_in_list(heat, status, ("Waiting for Customer", "Waiting for 3rd Party", "On Hold"))
    assert picked == "On Hold" and await status.input_value() == "On Hold"


async def test_status_not_offered_names_what_the_list_shows(heat):
    status = await field_by_name(heat, "Status")
    with pytest.raises(LookupError, match=r"none of \['Fulfilled'\].*'Active', 'Logged', 'On Hold'"):
        await choose_in_list(heat, status, ("Fulfilled",))


async def test_open_tabs_are_reused(heat):
    assert await open_tab(heat, re.compile(r":\s*11186\s*$"))
    assert await heat.evaluate("window.picked") == "Incident: 11186"
    assert await open_tab(heat, re.compile(r"^\s*Incidents?(\s+saved\s+search\b.*)?\s*$", re.I))
    assert not await open_tab(heat, re.compile(r":\s*99999\s*$"))


async def test_child_tabs_need_a_count_so_the_menu_ci_button_never_matches(heat):
    pattern = count_tab("Configuration Item", "CI")
    loc = await find_clickable(heat, pattern)
    assert loc is not None and await loc.inner_text() == "Configuration Item (2)"
    assert not pattern.search("CI")
    await click_text(heat, re.compile(r"\+Task"), timeout_ms=1000)


async def test_active_role_is_read_from_the_header(heat):
    assert await active_role(heat) == "Administrator"
