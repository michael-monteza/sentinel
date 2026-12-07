"""Opening a record must double-click a real grid row, never HEAT's table-based top menu bar.

Live run: get_by_role('row').nth(1) returned the menu bar; double-clicking its centre opened
the Release workspace while the step reported 'opened (first row)'.
"""
from __future__ import annotations

import json

import pytest

from app.runners.ui_helpers import first_grid_row, open_grid_row, row_key

pytestmark = pytest.mark.browser

GRID = """<html><body><div role="grid" id="g"></div><p id="opened"></p><script>
  setTimeout(() => { document.getElementById('g').innerHTML =
    '<div role="row"><span role="columnheader">Incident</span><span role="columnheader">Summary</span></div>' +
    '<div role="row"><span role="gridcell">11186</span><span role="gridcell">Printer down</span></div>';
    document.querySelectorAll('[role=gridcell]').forEach(c => c.ondblclick = () =>
      parent.document.getElementById('opened').textContent = 'Incident 11186'); }, 1200);
  </script></body></html>"""
SHELL = """<html><body>
  <table style="width:1900px"><tr><td>logo</td></tr>
    <tr><td><a onclick="document.getElementById('opened').textContent='Release'"
             ondblclick="document.getElementById('opened').textContent='Release'"
             style="display:block;width:1900px;text-align:center">HOME INCIDENT RELEASE</a></td></tr></table>
  <iframe id="ws" style="width:1800px;height:400px"></iframe><p id="opened"></p>
  <script>document.getElementById('ws').srcdoc = %s;</script></body></html>"""


async def test_opens_the_grid_row_not_the_table_based_menu_bar(chromium_page):
    await chromium_page.set_content(SHELL % json.dumps(GRID).replace("</", "<\\/"))   # keep </script> inert
    row = await first_grid_row(chromium_page, timeout_ms=5000)   # waits for the late grid
    assert row is not None
    assert await row_key(row) == "11186"
    await open_grid_row(row)
    await chromium_page.wait_for_function(
        "() => document.getElementById('opened').textContent !== ''", timeout=3000)
    opened = await chromium_page.evaluate("() => document.getElementById('opened').textContent")
    assert opened == "Incident 11186"


async def test_no_grid_returns_none_instead_of_any_row(chromium_page):
    await chromium_page.set_content("<table><tr><td>a</td></tr><tr><td>menu</td></tr></table>")
    assert await first_grid_row(chromium_page, timeout_ms=300) is None
