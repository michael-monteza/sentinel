"""Ivanti HEAT specifics learned from live page captures (framework classes, never ext-gen ids).

* top tab strip: ``a.x-tab-right`` links ("Incident Saved Search: ...", "Incident: 11186")
* record child tabs: "Task (0)", "Configuration Item (2)" - a name plus a count
* form fields: ``x-frs-id-<FieldName>`` class on the input (e.g. ``x-frs-id-Status``)
* validated list fields: typing opens ``.x-combo-list-item`` choices
* active role: ``.x-role-label`` under the user card in the header
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from playwright.async_api import Locator, Page

from app.runners.ui_helpers import first_visible, frames_of

TOP_TABS = "a.x-tab-right, [role='tab']"
# not bare [role=option]: the rich-text editor's font <select> options would match
LIST_ITEMS = ".x-combo-list-item, .x-boundlist-item, [role='listbox'] [role='option']"


def count_tab(*names: str) -> re.Pattern[str]:
    """A record child tab such as 'Task (0)'. The count is required, so the top menu's bare
    'CI' button can never match."""
    body = "|".join(re.escape(n) for n in names)
    return re.compile(rf"^\s*({body})\s*\(\d+\)\s*$", re.I)


async def open_tab(page: Page, pattern: re.Pattern[str]) -> bool:
    """Click an already-open top tab whose title matches; False when none is open."""
    tabs = page.main_frame.locator(TOP_TABS).filter(has_text=pattern)
    loc = await first_visible([tabs])
    if loc is None:
        return False
    await loc.click()
    return True


async def field_by_name(page: Page, name: str) -> Optional[Locator]:
    """Visible input carrying HEAT's ``x-frs-id-<name>`` class, in any frame."""
    css = f"input.x-frs-id-{name}, textarea.x-frs-id-{name}, .x-frs-id-{name} input"
    for frame in frames_of(page):
        loc = await first_visible([frame.locator(css)])
        if loc is not None:
            return loc
    return None


async def _visible_items(page: Page) -> list[Locator]:
    for frame in frames_of(page):
        items = frame.locator(LIST_ITEMS)
        try:
            count = await items.count()
        except Exception:  # noqa: BLE001 - detached frame
            continue
        shown = [items.nth(i) for i in range(count)]
        shown = [loc for loc in shown if await loc.is_visible()]
        if shown:
            return shown
    return []


async def choose_in_list(page: Page, field: Locator, wanted: Iterable[str], timeout_ms: int = 6000) -> str:
    """Pick the first of ``wanted`` that the field's dropdown offers, then confirm the field shows it.
    Typing the first value opens HEAT's list; when the list shows none of them, the error names
    what was offered."""
    wanted = [w for w in wanted if w]
    await field.click()
    await field.fill("")
    await field.press("ArrowDown")                   # full list first: nothing filtered out
    items = await _wait_items(page, 2500)
    texts = [(await i.inner_text()).strip() for i in items]
    for value in wanted:
        idx = next((k for k, t in enumerate(texts) if t.lower() == value.lower()), None)
        if idx is None and not texts:                # list opens only on typing
            await field.fill("")
            await field.press_sequentially(value[:3], delay=60)
            items = await _wait_items(page, timeout_ms)
            texts = [(await i.inner_text()).strip() for i in items]
            idx = next((k for k, t in enumerate(texts) if t.lower() == value.lower()), None)
            if idx is None:
                texts = []                           # try the next value's prefix
        if idx is not None:
            await items[idx].click()
            await page.wait_for_timeout(500)
            shown = (await field.input_value()).strip()
            if shown.lower() != value.lower():
                raise LookupError(f"picked {value!r} but the field shows {shown!r}")
            return value
    await field.press("Escape")
    raise LookupError(f"none of {wanted} offered; the list shows {texts[:15] or 'nothing'}")


async def _wait_items(page: Page, timeout_ms: int) -> list[Locator]:
    elapsed = 0
    while True:
        items = await _visible_items(page)
        if items or elapsed >= timeout_ms:
            return items
        await page.wait_for_timeout(250)
        elapsed += 250


async def active_role(page: Page) -> Optional[str]:
    """Role Ivanti shows under the user card (e.g. 'Administrator'); None if not shown."""
    loc = await first_visible([page.main_frame.locator(".x-role-label")])
    if loc is None:
        return None
    text = (await loc.inner_text()).strip()
    return text or None
