"""Widening the empty saved search of HEAT's Asset LINK window, with bounded clicks.

SIT's Asset LINK window opens on a saved search (CI / ivnt_AssetService = P1) with no rows, and
its only criterion cannot be removed (run_20261207_122804: the remove button was disabled and the
step used its whole 60 s budget without a word). As the SIT admin does it by hand: set the
criterion's field to 'name' and its operator to 'Is Not Empty', then Search - every asset shows.
The criterion row's cells are ``<row>_field`` / ``<row>_condition``; every click is bounded and
every stage is reported through ``say``.
"""
from __future__ import annotations

import re
from typing import Awaitable, Callable, Optional

from playwright.async_api import Locator, Page

from app.runners.ui_helpers import first_visible, frames_of

ROWS = ".x-grid3-row"
Say = Callable[[str], Awaitable[None]]


async def click(loc: Locator, timeout_ms: int = 4000) -> bool:
    """Click, or fire the click directly when covered by a mask; never waits past ``timeout_ms``."""
    try:
        await loc.click(timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001 - covered / animating / disabled
        try:
            await loc.dispatch_event("click", timeout=timeout_ms)
            return True
        except Exception:  # noqa: BLE001 - gone
            return False


async def list_item(page: Page, text: re.Pattern[str], timeout_ms: int) -> Optional[Locator]:
    elapsed = 0
    while elapsed <= timeout_ms:
        for frame in frames_of(page):
            try:
                item = await first_visible([frame.locator(".x-combo-list-item").filter(has_text=text)])
            except Exception:  # noqa: BLE001 - detached frame
                continue
            if item is not None:
                return item
        await page.wait_for_timeout(250)
        elapsed += 250
    return None


async def _pick_from(page: Page, wrap: Optional[Locator], label: str, typed: Optional[str] = None) -> bool:
    """Open a criterion combo by its arrow and pick ``label``; for an editable combo, type to filter
    when the item is not offered at once."""
    if wrap is None:
        return False
    item_text = re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
    trigger = wrap.locator("img.x-form-trigger").first
    if not await click(trigger if await trigger.count() else wrap.locator("input").first):
        return False
    item = await list_item(page, item_text, 4000)
    if item is None and typed:
        field = wrap.locator("input").first
        try:
            await field.fill(typed, timeout=3000)
        except Exception:  # noqa: BLE001 - read-only combo
            pass
        item = await list_item(page, item_text, 4000)
    if item is None:
        await page.keyboard.press("Escape")
        return False
    ok = await click(item)
    await page.wait_for_timeout(500)
    return ok


async def _cell(win: Locator, suffix: str, fallback: str) -> Optional[Locator]:
    return await first_visible([win.locator(f"td[id$='{suffix}'] .x-form-field-trigger-wrap"),
                                win.locator(fallback)])


async def _rows_after(page: Page, win: Locator, search: Locator, timeout_ms: int) -> int:
    await click(search)
    elapsed = 0
    while elapsed < timeout_ms:
        n = await win.locator(ROWS).count()
        if n:
            return n
        await page.wait_for_timeout(250)
        elapsed += 250
    return 0


async def widen_search(page: Page, win: Locator, say: Say, timeout_ms: int = 10_000) -> bool:
    """Criterion field 'name', operator 'Is Not Empty', Search; True once the window shows rows."""
    search = await first_visible([win.get_by_role("button", name=re.compile(r"^\s*search\s*$", re.I))])
    if search is None:
        await say("no Search button to widen the empty default search")
        return False
    field = await _cell(win, "_field", ".x-search-condition .x-form-field-trigger-wrap:has(input:not([readonly]):not(.x-search-related))")
    if not await _pick_from(page, field, "name", typed="name"):
        await say("could not set the criterion field to 'name'")
        return False
    operator = await _cell(win, "_condition", ".x-form-field-trigger-wrap:has(input.x-trigger-noedit:not(.x-tbar-page-size))")
    if not await _pick_from(page, operator, "is not empty"):
        await say("could not set the criterion operator to 'Is Not Empty'")
        return False
    n = await _rows_after(page, win, search, timeout_ms)
    await say(f"searched with name Is Not Empty: {n} row(s)")
    return n > 0
