"""BaseRunner against a routed mock HEAT site (real Chromium, no network)."""
from __future__ import annotations

import asyncio

import pytest
from PIL import Image

from app.runners.base_runner import BaseRunner, LoginError
from app.runners.runner_models import Credentials, RunSession, StepMeta, StepOutcome

pytestmark = pytest.mark.browser
PASSWORD = "Sup3r-Secret!"

LOGIN_HTML = """<html><body><form onsubmit="event.preventDefault();
  if (document.querySelector('[name=pwd]').value === 'Sup3r-Secret!') location.href='/HEAT/roles.html';
  else document.body.insertAdjacentHTML('beforeend','<p>Invalid credentials</p>');">
  <label for="u">User Name</label><input id="u" name="username">
  <label for="p">Password</label><input id="p" name="pwd" type="password">
  <button type="submit">Log In</button></form></body></html>"""
ROLES_HTML = """<html><body><h1>Select a role</h1>
  <a href="/HEAT/app.html?role=ssp">Self Service</a>
  <a href="/HEAT/app.html?role=sda">Service Desk Analyst</a></body></html>"""
APP_HTML = """<html><body><div role="tablist"><span role="tab">Incident</span></div>
  <div role="tabpanel"><button data-qtip="Save">Save</button>
  <div style="height:3000px">tall workspace</div></div></body></html>"""


async def route_heat(route):
    path = route.request.url.split("sentinel.test", 1)[1].split("?")[0]
    body = {"/HEAT/": LOGIN_HTML, "/HEAT/roles.html": ROLES_HTML, "/HEAT/app.html": APP_HTML}.get(path)
    await route.fulfill(status=200 if body else 404, content_type="text/html", body=body or "nf")


@pytest.fixture
def session(tmp_path):
    return RunSession(run_id="run_test", base_url="http://sentinel.test/HEAT/Default.aspx#123",
                      credentials=Credentials("analyst1", PASSWORD), screenshots_root=tmp_path,
                      step_timeout_s=3)


async def started(session, browser, events):
    async def on_event(e):
        events.append(e)
    runner = BaseRunner(session, on_event, browser=browser)
    await runner.start()
    await runner.context.route("**/*", route_heat)
    return runner


META = StepMeta("Incident (ServiceDesk)", 1, "Login to Ivanti ITSM")


async def test_login_role_switch_and_screenshot_on_pass(session, chromium_browser):
    events: list[dict] = []
    runner = await started(session, chromium_browser, events)
    try:
        assert runner.page.viewport_size == {"width": 1920, "height": 1080}
        result = await runner.run_step(META, lambda: asyncio.sleep(0, StepOutcome.passed("in")),
                                       role="Service Desk Analyst")
    finally:
        await runner.close()
    assert result.status == "PASSED" and runner.current_role == "Service Desk Analyst"
    assert result.screenshot_path.name == "incident_servicedesk_step_1_pass.png"
    assert result.screenshot_path.parent == session.screenshots_dir
    with Image.open(result.screenshot_path) as img:
        assert img.width == 1920 and img.height > 1080            # full-page capture
    assert [e["status"] for e in events] == ["RUNNING", "PASSED"]
    final = events[-1]
    assert set(final) >= {"run_id", "timestamp", "sheet", "step_no", "process_step", "status",
                          "duration_ms", "message", "screenshot_url"}
    assert final["screenshot_url"].endswith("/run_test/incident_servicedesk_step_1_pass.png")
    assert result.tested_by == "analyst1"
    assert PASSWORD not in repr(events) and PASSWORD not in repr(session)


async def test_failed_and_timed_out_steps_still_capture_proof(session, chromium_browser):
    events: list[dict] = []
    runner = await started(session, chromium_browser, events)

    async def boom():
        raise LookupError("no visible control matching 'New'")

    async def hang():
        await asyncio.sleep(10)
    try:
        failed = await runner.run_step(StepMeta("S", 2, "Create"), boom, role="Self Service")
        timed_out = await runner.run_step(StepMeta("S", 3, "Slow"), hang)
    finally:
        await runner.close()
    assert failed.status == "FAILED" and "no visible control" in failed.message
    assert failed.screenshot_path.name == "s_step_2_fail.png" and failed.screenshot_path.is_file()
    assert timed_out.status == "FAILED" and "timed out after 3s" in timed_out.message
    assert timed_out.screenshot_path.is_file()
    assert [e["status"] for e in events if e["status"] != "RUNNING"] == ["FAILED", "FAILED"]


async def test_bad_credentials_fail_the_step_with_proof(session, chromium_browser):
    session.credentials = Credentials("analyst1", "wrong")
    runner = await started(session, chromium_browser, [])
    try:
        result = await runner.run_step(META, lambda: asyncio.sleep(0, None))
    finally:
        await runner.close()
    assert result.status == "FAILED" and LoginError.__name__ in result.message
    assert result.screenshot_path.is_file() and "wrong" not in result.message


async def test_refused_login_is_not_retried_on_later_steps(session, chromium_browser):
    """run_20261207_084153: 'Access denied' was retried on all 10 steps (account lockout risk)."""
    session.credentials = Credentials("analyst1", "wrong")
    runner = await started(session, chromium_browser, [])
    posts: list[str] = []
    runner.page.on("framenavigated", lambda f: posts.append(f.url) if f == runner.page.main_frame else None)
    try:
        first = await runner.run_step(META, lambda: asyncio.sleep(0, None))
        loads = len(posts)
        second = await runner.run_step(StepMeta("S", 2, "Next"), lambda: asyncio.sleep(0, None))
    finally:
        await runner.close()
    assert "Invalid credentials" in first.message
    assert second.status == "FAILED" and "not retried" in second.message and len(posts) == loads


async def test_failed_step_closes_the_window_it_left_open(session, chromium_browser):
    """run_20261207_084228: the Asset LINK window stayed over steps 9, 7 and 8 (all timed out)."""
    runner = await started(session, chromium_browser, [])

    async def leave_window():
        await runner.page.set_content('<div id="w" class="x-window"><button onclick="'
                                      "document.getElementById('w').style.display='none'\">Cancel</button></div>")
        raise AssertionError("search window stayed open")
    try:
        await runner.run_step(StepMeta("S", 10, "Link"), leave_window, needs_session=False)
        assert not await runner.page.locator("#w").is_visible()
    finally:
        await runner.close()


async def test_info_skip_and_broken_telemetry_never_break_a_run(session, chromium_browser):
    async def broken(_e):
        raise RuntimeError("websocket gone")
    runner = BaseRunner(session, broken, browser=chromium_browser)
    await runner.start()
    try:
        result = await runner.skip_step(StepMeta("IT Asset - Discovery", 1, "Login to EPM"),
                                        "Windows-only")
    finally:
        await runner.close()
    assert result.status == "INFO" and result.screenshot_path.name.endswith("_info.png")
