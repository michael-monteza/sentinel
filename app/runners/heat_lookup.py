"""HEAT lookup and link windows, from run_20261206_212728 and inspection 20261206_214315 captures.

Customer (``x-frs-id-ProfileLink``) is a lookup, not a pick-list: typing a name and leaving the
field resolves a unique match; otherwise HEAT opens "Find Contact" - an
``.x-link-search-advanced-window`` (NOT ``.x-window``) with a ``.x-grid3-row`` grid,
``a.x-link-search`` ("Use Selected Contact") and an ``a`` "Cancel". It took over 8 s to draw.
The Details tab's Asset "LINK" opens an ``.x-window`` search panel (``.x-search-panel-body``)
with buttons "Select" / "Cancel"; its default saved search (CI / ivnt_AssetService = P1) is empty.
"""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import Locator, Page

from app.runners.heat_forms import dismiss_windows
from app.runners.heat_search import click as _click, widen_search
from app.runners.ui_helpers import first_visible, frames_of

SEARCH_WINDOW = ".x-link-search-advanced-window:visible, .x-window:visible:has(.x-search-panel-body)"
CONFIRM = re.compile(r"^\s*(select|use selected\b.*)\s*$", re.I)
ROWS = ".x-grid3-row"
CELLS = ".x-grid3-cell-inner"


async def search_window(page: Page, timeout_ms: int = 3000) -> Optional[Locator]:
    """The visible lookup search window, in any frame; None if none opens in time."""
    elapsed = 0
    while True:
        for frame in frames_of(page):
            try:
                loc = await first_visible([frame.locator(SEARCH_WINDOW)])
            except Exception:  # noqa: BLE001 - detached frame
                continue
            if loc is not None:
                return loc
        if elapsed >= timeout_ms:
            return None
        await page.wait_for_timeout(250)
        elapsed += 250


async def _row_matching(win: Locator, wanted: Optional[str]) -> Optional[Locator]:
    rows = win.locator(ROWS)
    count = await rows.count()
    if wanted is None:
        return rows.first if count else None
    for i in range(count):
        cells = [c.strip().lower() for c in await rows.nth(i).locator(CELLS).all_inner_texts()]
        if wanted.strip().lower() in cells:
            return rows.nth(i)
    return None


async def pick_in_window(page: Page, win: Locator, wanted: Optional[str], note=None) -> str:
    """Select the row showing ``wanted`` (any column, exact) - or the first row when nothing is
    wanted - and press 'Use Selected ...'. No match: Cancel and fail with what was offered."""
    header = win.locator("[class*='window-header-text']")
    title = " ".join((await header.first.inner_text(timeout=2000)).split()) if await header.count() else ""
    async def say(msg: str) -> None:            # progress for the run log (a timeout hides the stage)
        if note is not None:
            await note(f"{title or 'search window'}: {msg}")
    await say(f"open, {await win.locator(ROWS).count()} row(s)")
    row = await _row_matching(win, wanted)
    if row is None and await win.locator(".x-search-panel-body").count() and await widen_search(page, win, say):
        row = await _row_matching(win, wanted)
    if row is None:
        offered = [" ".join(t.split())[:40] for t in (await win.locator(ROWS).all_inner_texts())[:6]]
        cancel = await first_visible([win.get_by_text(re.compile(r"^\s*cancel\s*$", re.I))])
        if cancel is not None:
            await _click(cancel)
        what = f"no row for {wanted!r}" if wanted else "no rows (its default search may filter everything out)"
        raise LookupError(f"{title or 'search window'}: {what}; shows {offered or 'nothing'}"
                          " - set the value in the profile/overrides")
    cells = [" ".join(c.split()) for c in await row.locator(CELLS).all_inner_texts()]
    selected = await _select_row(page, row)
    picked = wanted or " / ".join(c for c in cells[:2] if c)
    key = wanted or next((c for c in cells[1:2] + cells[:1] if c), "")
    confirm = await first_visible([win.locator("a.x-link-search"), win.get_by_role("button", name=CONFIRM)])
    if confirm is None:
        raise LookupError(f"{title or 'lookup window'}: no Select / Use Selected button")
    await say(f"row {' / '.join(cells[:2])!r} {'selected' if selected else 'NOT marked selected'}; pressing Select")
    await _click(confirm)
    for _ in range(32):                       # the window closes once HEAT accepted the pick
        if not await win.is_visible():
            return picked
        if key and not await win.locator(ROWS).filter(has_text=key).count():
            # run_20261207_084228: after Select the Asset window stayed up, reset to its default
            # search. Close it; the caller checks the record really shows the link.
            await say("window stayed open and reset to its default search after Select; closing it")
            await dismiss_windows(page, rounds=1)
            return picked
        await page.wait_for_timeout(250)
    await dismiss_windows(page, rounds=1)
    raise AssertionError(f"{title or 'search window'} stayed open after selecting {picked!r}")


async def _select_row(page: Page, row: Locator) -> bool:
    """Click until ExtJS marks the row selected (x-grid3-row-selected); Select ignores unselected rows."""
    for target in (row.locator(CELLS).first, row.locator(CELLS).nth(1), row):
        if not await target.count():
            continue
        await _click(target)
        await page.wait_for_timeout(300)
        if "x-grid3-row-selected" in (await row.get_attribute("class") or ""):
            return True
    return False


# values of the form's OTHER fields: a resolved lookup fills them (the lookup's own value may be cleared)
FORM_VALUES_JS = "e => [...e.ownerDocument.querySelectorAll('input[frsqa_fname]')].filter(x => x !== e).map(x => x.value).join('|')"


async def _resolved_or_window(page: Page, field: Locator, before: Optional[str], timeout_ms: int) -> Optional[Locator]:
    """Wait for HEAT's answer to a lookup: the search window (returned), or the lookup filling
    other fields of the form (Customer -> OrgUnitID, Org/Acct...: resolved, returns None).
    On SIT the Find Contact window took over 8 s to draw."""
    elapsed = 0
    while elapsed < timeout_ms:
        win = await search_window(page, 0)
        if win is not None:
            return win
        try:
            if before is not None and await field.evaluate(FORM_VALUES_JS) != before:
                await page.wait_for_timeout(500)
                return await search_window(page, 0)
        except Exception:  # noqa: BLE001 - form redrawn
            pass
        await page.wait_for_timeout(250)
        elapsed += 250
    return None


async def fill_lookup(page: Page, field: Locator, value: Optional[str], window_ms: int = 12_000) -> str:
    """Type ``value`` and leave the field; answer the search window if HEAT opens one.
    With no value, open the search with the magnifier and take the first row."""
    before: Optional[str] = None
    if value:
        await field.fill(value)
        before = await field.evaluate(FORM_VALUES_JS)
        await field.press("Tab")
    else:
        trigger = field.locator("xpath=ancestor::*[contains(@class,'x-form-field-trigger-wrap')][1]"
                                "//*[contains(@class,'x-icon-magnifier')]")
        await (trigger.first if await trigger.count() else field).click()
    win = await _resolved_or_window(page, field, before, window_ms)
    if win is not None:
        picked = await pick_in_window(page, win, value)
        return picked
    shown = (await field.input_value()).strip()
    if value and not shown:
        raise LookupError(f"lookup cleared {value!r} (no such record)")
    return shown or (value or "")


async def signed_in_name(page: Page) -> Optional[str]:
    """Display name on the header user card, above the role label ('Heat Admin')."""
    role = await first_visible([page.main_frame.locator(".x-role-label")])
    if role is None:
        return None
    text = await role.evaluate("e => (e.parentElement && e.parentElement.innerText) || ''")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    role_text = (await role.inner_text()).strip()
    names = [ln for ln in lines if ln != role_text]
    return names[0] if names else None


LINK = re.compile(r"^\s*link\s*$", re.I)        # never "Link Customer's Asset"


async def open_link_dialog(page: Page) -> bool:
    """Click the record's exact 'LINK' button (SIT: Details tab, Asset section); False if none.
    Opens the Details child tab first: after a task step the TASK tab is in front."""
    for frame in frames_of(page):
        try:
            details = await first_visible([frame.locator("a.x-flex-tab-right").filter(
                has_text=re.compile(r"^\s*details\s*$", re.I))])
        except Exception:  # noqa: BLE001 - detached frame
            continue
        if details is not None:
            await _click(details, 10_000)
            await page.wait_for_timeout(1000)
            break
    for frame in frames_of(page):
        try:
            loc = await first_visible([frame.get_by_role("button", name=LINK), frame.get_by_text(LINK)])
        except Exception:  # noqa: BLE001 - detached frame
            continue
        if loc is not None:
            return await _click(loc, 10_000)
    return False
