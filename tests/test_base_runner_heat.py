"""BaseRunner against a HEAT-like mock: loading canvas after login, role <select>, session cookie.

Reproduces the first live run's failures: a grey 'loading' page judged as logged in, and a
second Login step that found no form because the session cookie was still valid.
"""
from __future__ import annotations

import asyncio

import pytest
from PIL import Image

from app.runners.base_runner import BaseRunner, LoginError
from app.runners.runner_models import Credentials, RunSession, StepMeta, StepOutcome

pytestmark = pytest.mark.browser
PASSWORD = "Heat-Pass-1!"

LOGIN = """<html><body><form onsubmit="event.preventDefault();
  if (document.getElementById('Password').value !== '%s') {
    document.getElementById('err').textContent = 'Invalid user name or password'; return; }
  document.cookie = 'auth=1; path=/'; location.href = '/HEAT/role.html';">
  <label for="UserName">User name</label><input id="UserName" name="UserName" placeholder="User Name">
  <label for="Password">Password</label><input id="Password" name="Password" type="password">
  <button type="submit">Login</button><p id="err"></p></form></body></html>""" % PASSWORD
ROLE = """<html><body><form onsubmit="event.preventDefault();
  document.cookie = 'role=' + encodeURIComponent(document.getElementById('Role').value) + '; path=/';
  location.href = '/HEAT/app.html';">
  <label for="Role">Role</label><select id="Role" name="Role">
  <option>Self Service</option><option>Service Desk Analyst</option></select>
  <button type="submit">Continue</button></form></body></html>"""
APP = """<html><body style="background:#e5e5e5"><div id="mask">Loading...</div><script>
  setTimeout(() => { document.body.style.background = '#fff';
    const role = decodeURIComponent((document.cookie.match(/role=([^;]+)/) || [])[1] || 'none');
    document.body.innerHTML = '<div role="tablist"><span role="tab">Incident</span></div>' +
      '<div role="tabpanel"><h1>Workspace for ' + role + '</h1><button>Save</button></div>'; }, 1500);
  </script></body></html>"""


async def route_heat(route):
    path = route.request.url.split("heat.test", 1)[1].split("?")[0]
    cookies = route.request.headers.get("cookie", "")
    if path in ("/HEAT/", "/HEAT/Default.aspx"):
        body = APP if "auth=1" in cookies else LOGIN     # signed-in users skip the form
    else:
        body = {"/HEAT/role.html": ROLE, "/HEAT/app.html": APP}.get(path)
    await route.fulfill(status=200 if body else 404, content_type="text/html", body=body or "nf")


@pytest.fixture
def session(tmp_path):
    return RunSession(run_id="run_heat", base_url="http://heat.test/HEAT/", screenshots_root=tmp_path,
                      credentials=Credentials("uat.tester", PASSWORD), step_timeout_s=20)


async def started(session, browser) -> BaseRunner:
    runner = BaseRunner(session, None, browser=browser)
    await runner.start()
    await runner.context.route("**/*", route_heat)
    return runner


async def heading(runner) -> str:
    return await runner.page.locator("h1").inner_text()


async def test_waits_for_loading_canvas_and_picks_role_from_dropdown(session, chromium_browser):
    runner = await started(session, chromium_browser)
    try:
        result = await runner.run_step(StepMeta("Incident (Self-Service)", 1, "Login"),
                                       lambda: asyncio.sleep(0, StepOutcome.passed()), role="Self Service")
        assert result.status == "PASSED", result.message
        assert await heading(runner) == "Workspace for Self Service"     # app drawn, not grey
        with Image.open(result.screenshot_path) as img:                  # proof shows real content
            assert img.convert("RGB").getpixel((5, 5)) == (255, 255, 255)
    finally:
        await runner.close()


async def test_second_login_step_and_role_switch_reuse_cleanly(session, chromium_browser):
    runner = await started(session, chromium_browser)
    try:
        await runner.login("Self Service")
        await runner.relogin("Service Desk Analyst")      # cookie still valid -> must not fail
        assert await heading(runner) == "Workspace for Service Desk Analyst"
        await runner.ensure_session("Self Service")        # no role menu in app -> fresh sign-in
        assert await heading(runner) == "Workspace for Self Service"
        assert runner.current_role == "Self Service"
    finally:
        await runner.close()


async def test_role_not_offered_lists_the_offered_roles(session, chromium_browser):
    runner = await started(session, chromium_browser)
    try:
        with pytest.raises(LoginError, match=r"'Admin' is not offered.*Self Service.*Service Desk Analyst"):
            await runner.login("Admin")
    finally:
        await runner.close()


async def test_bad_password_reports_the_page_error(session, chromium_browser):
    session.credentials = Credentials("uat.tester", "wrong")
    runner = await started(session, chromium_browser)
    try:
        with pytest.raises(LoginError, match="Invalid user name or password"):
            await runner.login("Self Service")
    finally:
        await runner.close()
