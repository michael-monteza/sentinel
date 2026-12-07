"""Readiness checks for Ivanti HEAT's single-page app (no ExtJS ids, no class hashes).

HEAT returns its HTML long before the workspace is drawn: right after login the page is a grey
canvas with a loading mask. Steps and proof screenshots must wait until real content shows.
"""
from __future__ import annotations

import asyncio
import re
from typing import Optional

from playwright.async_api import Page

from app.runners.ui_helpers import first_visible, frames_of

LOADING = re.compile(r"^\s*(loading|please\s+wait)\b.{0,20}$", re.I)
LOGIN_ERROR = re.compile(r"invalid|incorrect|failed|locked|disabled|expired|not\s+authori[sz]ed", re.I)
MIN_TEXT = 20   # characters of visible text that mean "something is drawn"


async def settle(page: Page, timeout_ms: int = 5000) -> None:
    """Best-effort wait for network quiet (HEAT long-polls, so this may never fully settle)."""
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:  # noqa: BLE001 - timeouts are expected on busy pages
        pass


async def visible_text_length(page: Page) -> int:
    total = 0
    for frame in frames_of(page):
        try:
            total += await frame.evaluate("() => (document.body && document.body.innerText || '').trim().length")
        except Exception:  # noqa: BLE001 - detached / cross-origin frames
            continue
    return total


async def loading_visible(page: Page) -> bool:
    for frame in frames_of(page):
        try:
            if await first_visible([frame.get_by_text(LOADING), frame.locator(".x-mask-msg")]) is not None:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


async def wait_app_ready(page: Page, timeout_ms: int = 12_000) -> bool:
    """True once the page shows real content and no loading mask; False on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1000
    while True:
        await settle(page, 1500)
        if await visible_text_length(page) >= MIN_TEXT and not await loading_visible(page):
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.4)


async def login_error_text(page: Page) -> Optional[str]:
    """Visible error message on the login page (e.g. 'Invalid user name or password')."""
    loc = await first_visible([page.get_by_role("alert"), page.get_by_text(LOGIN_ERROR)])
    if loc is None:
        return None
    try:
        return (await loc.inner_text()).strip()[:200] or None
    except Exception:  # noqa: BLE001
        return None


async def role_select(page: Page):
    """A visible native <select> on the page that offers roles (HEAT's post-login role picker)."""
    for frame in frames_of(page):
        loc = await first_visible([frame.get_by_label(re.compile(r"role", re.I)),
                                   frame.locator("select[name*='role' i], select[id*='role' i]")])
        if loc is not None and await loc.evaluate("e => e.tagName") == "SELECT":
            return loc
    return None


async def select_options(select) -> list[str]:
    return [t.strip() for t in await select.evaluate(
        "s => [...s.options].map(o => o.text)") if t.strip()]
