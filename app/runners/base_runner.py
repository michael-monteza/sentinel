"""Async Playwright execution engine for any Ivanti HEAT / Neurons target URL.

* fresh isolated ``BrowserContext`` per run (1920x1080, ``ignore_https_errors=True``)
* login + role switching; 20 s per step; full-page PNG proof on EVERY step (after page settles)
* async ``on_event(event_dict)`` telemetry in the ARCHITECTURE.md WebSocket schema
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from app.core.excel_models import StepResult
from app.core.ivanti_config import slugify, ui_entry_url
from app.runners.runner_models import (
    VIEWPORT, EventCallback, RunSession, StepMeta, StepOutcome, make_event, screenshot_url, utc_now,
)
from app.runners.heat_forms import dismiss_windows
from app.runners.page_capture import capture_page, save_screenshot
from app.runners.page_ready import login_error_text, role_select, select_options, settle, wait_app_ready
from app.runners.ui_helpers import first_visible, frames_of

log = logging.getLogger(__name__)

Action = Callable[[], Awaitable[Optional[StepOutcome]]]
_LOGIN_BUTTON = re.compile(r"^\s*(log\s*in|sign\s*in|login)\s*$", re.I)
_ROLE_MENU = re.compile(r"change\s+role|switch\s+role|^\s*role\s*$", re.I)
_STATUS_SUFFIX = {"PASSED": "pass", "FAILED": "fail", "INFO": "info", "SCHEMA_DRIFT": "drift"}


class LoginError(RuntimeError):
    pass


class BaseRunner:
    """Use as ``async with BaseRunner(session, on_event) as runner: ...``."""

    def __init__(self, session: RunSession, on_event: Optional[EventCallback] = None,
                 browser: Optional[Browser] = None):
        self.session, self.on_event, self.browser = session, on_event, browser
        self._owns_browser = browser is None
        self._pw: Any = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.current_role: Optional[str] = None
        self.logged_in = False
        self.state: dict[str, Any] = {}   # shared between steps (created ticket ids, ...)

    @property
    def timeout_ms(self) -> int:
        return int(self.session.step_timeout_s * 1000)

    # ------------------------------------------------------------------ lifecycle
    async def __aenter__(self) -> "BaseRunner":
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def start(self) -> Page:
        if self.browser is None:
            self._pw = await async_playwright().start()
            self.browser = await self._pw.chromium.launch(headless=self.session.headless)
        self.context = await self.browser.new_context(viewport=VIEWPORT, ignore_https_errors=True)
        self.context.set_default_timeout(self.timeout_ms)
        self.page = await self.context.new_page()
        self.session.screenshots_dir.mkdir(parents=True, exist_ok=True)
        return self.page

    async def close(self) -> None:
        if self.context is not None:
            await self.context.close()
            self.context = None
        if self._owns_browser and self.browser is not None:
            await self.browser.close()
            self.browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None

    # ------------------------------------------------------------------ telemetry
    async def emit(self, event: dict) -> None:
        if self.on_event is None:
            return
        try:
            await self.on_event(event)
        except Exception:  # telemetry must never break a run
            log.exception("on_event callback failed")

    async def info(self, message: str, meta: Optional[StepMeta] = None) -> None:
        await self.emit(make_event(self.session.run_id, meta, "INFO", message))

    # ------------------------------------------------------------------ login / roles
    async def _login_form(self, page: Page):
        user = await first_visible([
            page.get_by_label(re.compile(r"user\s*(name|id)?|login\s*id", re.I)),
            page.get_by_placeholder(re.compile(r"user", re.I)),
            page.locator("input[name*='user' i]:visible"),
        ])
        password = await first_visible([page.locator("input[type='password']")])
        return (user, password) if user is not None and password is not None else None

    async def login(self, role: Optional[str] = None) -> None:
        """Open the target, sign in, pick the role, and wait until Ivanti has really loaded."""
        if self.state.get("login_refused"):   # run_20261207_084153: 10 retries of a refused login
            raise LoginError(f"not retried, the server refused the login: {self.state['login_refused']}")
        page = self._require_page()
        await page.goto(ui_entry_url(self.session.base_url), wait_until="domcontentloaded")
        await settle(page, 8000)
        form = await self._login_form(page)
        if form is None and self.context is not None:   # still signed in: start a clean session
            await self.context.clear_cookies()
            await page.goto(ui_entry_url(self.session.base_url), wait_until="domcontentloaded")
            await settle(page, 8000)
            form = await self._login_form(page)
        if form is None:
            raise LoginError("login form not found at the target URL")
        user, password = form
        await user.fill(self.session.credentials.username)
        await password.fill(self.session.credentials.password)
        button = await first_visible([page.get_by_role("button", name=_LOGIN_BUTTON),
                                      page.locator("button[type='submit'], input[type='submit']")])
        await (button.click() if button is not None else password.press("Enter"))
        await settle(page, 8000)
        if await role_select(page) is None and await self._login_form(page) is not None:
            error = self.state["login_refused"] = await login_error_text(page) or "check credentials"
            raise LoginError(f"still on the login page after submit: {error}")
        self.logged_in = True
        await self.select_role(role or self.session.default_role, after_login=True)
        if not await wait_app_ready(page, 12_000):
            raise LoginError("Ivanti did not finish loading after login (loading screen never cleared)")

    async def relogin(self, role: Optional[str] = None) -> None:
        """Fresh sign-in (clears the session first) - used by Login steps and role switches."""
        if self.context is not None:
            await self.context.clear_cookies()
        self.logged_in, self.current_role = False, None
        await self.login(role)

    async def select_role(self, role: Optional[str], after_login: bool = False) -> None:
        """Pick a role: HEAT's role dropdown, a role tile/link, or the header 'Change Role' menu.
        Without a role menu in the app, switching roles signs in again with the new role."""
        if not role or role == self.current_role:
            return
        page = self._require_page()
        picker = await role_select(page)
        if picker is not None:
            offered = await select_options(picker)
            match = next((o for o in offered if o.lower() == role.lower()), None)
            if match is None:
                raise LoginError(f"role {role!r} is not offered to this user; offered: {offered}")
            await picker.select_option(label=match)
            button = await first_visible([page.get_by_role("button", name=re.compile(
                r"log\s*in|sign\s*in|continue|ok|select", re.I)), page.locator("[type='submit']")])
            await (button.click() if button is not None else picker.press("Enter"))
            await settle(page, 8000)
            self.current_role = role
            return
        exact = re.compile(rf"^\s*{re.escape(role)}\s*$", re.I)
        tile = await self._find_text(page, exact)
        if tile is None and not after_login:
            menu = await first_visible([page.get_by_role("button", name=_ROLE_MENU),
                                        page.get_by_role("menuitem", name=_ROLE_MENU),
                                        page.locator("[data-qtip]").filter(has_text=_ROLE_MENU)])
            if menu is not None:
                await menu.click()
                tile = await self._find_text(page, exact)
            if tile is None:
                await self.relogin(role)
                return
        if tile is None:   # single-role users land straight in the workspace
            log.info("No role chooser shown after login; assuming role %r is active", role)
            self.current_role = role
            return
        await tile.click()
        await settle(page, 8000)
        self.current_role = role

    async def ensure_session(self, role: Optional[str]) -> None:
        if not self.logged_in:
            await self.login(role)
        elif role:
            await self.select_role(role)

    async def _find_text(self, page: Page, pattern: re.Pattern[str]):
        for frame in frames_of(page):
            loc = await first_visible([frame.get_by_role("link", name=pattern),
                                       frame.get_by_role("button", name=pattern),
                                       frame.get_by_role("option", name=pattern),
                                       frame.get_by_text(pattern)])
            if loc is not None:
                return loc
        return None

    # ------------------------------------------------------------------ steps
    async def screenshot(self, meta: StepMeta, status: str, note: str = "") -> tuple[Optional[Path], Optional[Path]]:
        """Full-page proof PNG; a FAILED step also gets a page capture (see page_capture.py)."""
        name = f"{slugify(meta.sheet, 40)}_step_{slugify(str(meta.step_no), 12)}_{_STATUS_SUFFIX[status]}.png"
        shot = await save_screenshot(self.page, self.session.screenshots_dir / name, self.timeout_ms)
        secrets = (self.session.credentials.password,)
        return shot, (await capture_page(self.page, shot, note, secrets) if status == "FAILED" else None)

    async def run_step(self, meta: StepMeta, action: Action, role: Optional[str] = None,
                       needs_session: bool = True) -> StepResult:
        await self.emit(make_event(self.session.run_id, meta, "RUNNING", "started"))
        started = utc_now()
        t0 = time.perf_counter()
        try:
            async def body() -> Optional[StepOutcome]:
                if needs_session:
                    await self.ensure_session(role)
                return await action()
            outcome = await asyncio.wait_for(body(), timeout=self.session.step_timeout_s) \
                or StepOutcome.passed()
        except asyncio.TimeoutError:
            outcome = StepOutcome("FAILED", f"step timed out after {self.session.step_timeout_s:g}s")
        except Exception as e:
            outcome = StepOutcome("FAILED", f"{type(e).__name__}: {e}"[:500])
        return await self._finish(meta, outcome, started, t0)

    async def skip_step(self, meta: StepMeta, message: str) -> StepResult:
        await self.emit(make_event(self.session.run_id, meta, "RUNNING", "started"))
        return await self._finish(meta, StepOutcome.info(message), utc_now(), time.perf_counter())

    async def _finish(self, meta: StepMeta, outcome: StepOutcome, started, t0: float) -> StepResult:
        if self.page is not None:   # proofs must show the drawn page, not a loading canvas
            await wait_app_ready(self.page, 4000)
        shot, capture = await self.screenshot(meta, outcome.status, outcome.message)
        if outcome.status == "FAILED" and self.page is not None:   # a left-open window blocks the next step
            await dismiss_windows(self.page)
        duration = int((time.perf_counter() - t0) * 1000)
        await self.emit(make_event(self.session.run_id, meta, outcome.status, outcome.message,
                                   duration, screenshot_url(shot) if shot else None, data=outcome.data,
                                   page_capture_url=screenshot_url(capture) if capture else None))
        return StepResult(sheet=meta.sheet, step_no=meta.step_no, status=outcome.status,
                          started_at=started, finished_at=utc_now(), screenshot_path=shot,
                          message=outcome.message, tested_by=self.session.credentials.username)

    def _require_page(self) -> Page:
        if self.page is None:
            raise RuntimeError("runner not started")
        return self.page
