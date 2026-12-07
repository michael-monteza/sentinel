"""FAILED steps save a page capture (ARIA snapshot + control map + cleaned DOM); PASSED steps don't."""
from __future__ import annotations

import gzip
import json

import pytest

from app.runners.base_runner import BaseRunner
from app.runners.page_capture import capture_paths
from app.runners.runner_models import Credentials, RunSession, StepMeta, StepOutcome

pytestmark = pytest.mark.browser

WORKSPACE = """<html><body>
  <form><input type="hidden" name="__VIEWSTATE" value="SECRET-VIEWSTATE">
  <input type="password" name="pw" value="SECRET-PW"></form>
  <input aria-label="Echo" value="Run-Pass-77">
  <div class="x-toolbar"><a class="x-btn x-btn-noicon" data-qtip="New Incident"><span>New</span></a>
  <span class="x-btn ext-gen1234">Resolve</span></div>
  <div role="grid"><div role="row"><span role="gridcell">11186</span><span role="gridcell">Printer</span></div></div>
  <iframe id="f"></iframe>
  <script>document.getElementById('f').srcdoc = %s;</script></body></html>"""
INNER = "<html><body><button aria-label='Save record'>Save</button></body></html>"


@pytest.fixture
def session(tmp_path):
    return RunSession(run_id="run_cap", base_url="http://heat.test/HEAT/", screenshots_root=tmp_path,
                      credentials=Credentials("uat.tester", "Run-Pass-77"), step_timeout_s=20)


async def run(session, browser, outcome: StepOutcome):
    runner = BaseRunner(session, None, browser=browser)
    events: list[dict] = []
    runner.on_event = lambda e: _append(events, e)
    await runner.start()
    try:
        await runner.page.set_content(WORKSPACE % json.dumps(INNER).replace("</", "<\\/"))
        await runner.page.wait_for_timeout(300)
        result = await runner.run_step(StepMeta("Incident (ServiceDesk)", 3, "New"),
                                       lambda: _ret(outcome), needs_session=False)
    finally:
        await runner.close()
    return result, events[-1]


async def _append(events, e):
    events.append(e)


async def _ret(outcome):
    if outcome.status == "FAILED":
        raise LookupError(outcome.message)
    return outcome


async def test_failed_step_saves_readable_capture_without_secrets(session, chromium_browser):
    result, event = await run(session, chromium_browser, StepOutcome("FAILED", "no visible control 'New'"))
    assert result.status == "FAILED"
    text_path, html_path = capture_paths(result.screenshot_path)
    assert event["page_capture_url"].endswith(text_path.name)
    text = text_path.read_text(encoding="utf-8")
    assert "Step message: LookupError: no visible control 'New'" in text
    assert "frame 1:" in text                                    # iframe content captured too
    assert 'button "Save record"' in text                        # ARIA view of the iframe
    assert "New Incident" in text and "x-btn x-btn-noicon" in text   # qtip + framework classes
    assert "ext-gen1234" not in text                             # generated ids never suggested
    html = gzip.decompress(html_path.read_bytes()).decode("utf-8")
    assert "11186" in html and "<script" not in html
    assert "SECRET" not in text and "SECRET" not in html
    assert "Run-Pass-77" not in text and "Run-Pass-77" not in html   # the run's own password


async def test_passed_step_has_no_capture(session, chromium_browser):
    result, event = await run(session, chromium_browser, StepOutcome.passed("ok"))
    assert result.status == "PASSED" and event.get("page_capture_url") is None
    assert not capture_paths(result.screenshot_path)[0].exists()
