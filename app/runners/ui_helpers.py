"""Resilient, ExtJS-id-free locator helpers for the Ivanti HEAT web UI.

Locators are built from visible text, ARIA roles/labels and ``data-qtip`` only
(never ``ext-gen`` ids or generated class hashes). Ivanti renders workspaces
inside tab panels and iframes, so every lookup searches the active visible
panel of each frame.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional, Union

from playwright.async_api import Frame, Locator, Page

Scope = Union[Page, Frame, Locator]
TextLike = Union[str, re.Pattern[str]]

ACTIVE_PANEL = "[role='tabpanel']:visible"


def as_pattern(text: TextLike, exact: bool = False) -> re.Pattern[str]:
    if isinstance(text, re.Pattern):
        return text
    body = re.escape(text.strip())
    return re.compile(rf"^\s*{body}\s*$" if exact else body, re.I)


def frames_of(page: Page) -> list[Frame]:
    """Main frame first, then child frames (Ivanti nests workspaces in iframes)."""
    return [page.main_frame] + [f for f in page.frames if f is not page.main_frame]


def active_scopes(page: Page) -> list[Scope]:
    """Last visible tab panel of each frame, then each frame itself."""
    scopes: list[Scope] = []
    for frame in frames_of(page):
        scopes.append(frame.locator(ACTIVE_PANEL).last)
        scopes.append(frame)
    return scopes


def clickable_candidates(scope: Scope, text: TextLike) -> list[Locator]:
    """Buttons / links / tabs / menu items / qtip icons whose name matches text."""
    pat = as_pattern(text)
    exact = as_pattern(text, exact=True)
    return [
        scope.get_by_role("button", name=pat),
        scope.get_by_role("tab", name=pat),
        scope.get_by_role("link", name=pat),
        scope.get_by_role("menuitem", name=pat),
        scope.locator("[data-qtip]:visible").filter(has_text=pat),
        scope.get_by_text(exact),
    ]


async def first_visible(candidates: Iterable[Locator]) -> Optional[Locator]:
    for loc in candidates:
        try:
            count = await loc.count()
        except Exception:  # detached frame / invalid scope
            continue
        for i in range(count):
            item = loc.nth(i)
            try:
                if await item.is_visible():
                    return item
            except Exception:
                continue
    return None


CLICK_WAIT_MS = 8000   # HEAT draws workspace toolbars in iframes well after the tab opens


async def find_clickable(page: Page, text: TextLike, qtip: Optional[str] = None,
                         timeout_ms: int = 0, poll_ms: int = 250) -> Optional[Locator]:
    """Visible control matching text in any frame; polls up to ``timeout_ms`` for it to appear."""
    elapsed = 0
    while True:
        for scope in active_scopes(page):
            cands = clickable_candidates(scope, text)
            if qtip:
                cands.insert(0, scope.locator(f"[data-qtip='{qtip}']"))
            loc = await first_visible(cands)
            if loc is not None:
                return loc
        if elapsed >= timeout_ms:
            return None
        await page.wait_for_timeout(poll_ms)
        elapsed += poll_ms


async def click_text(page: Page, text: TextLike, *, qtip: Optional[str] = None,
                     double: bool = False, timeout_ms: int = CLICK_WAIT_MS) -> None:
    loc = await find_clickable(page, text, qtip, timeout_ms)
    if loc is None:
        raise LookupError(f"no visible control matching {text!r} after {timeout_ms / 1000:g}s")
    await (loc.dblclick() if double else loc.click())


async def find_field(page: Page, label: TextLike) -> Optional[Locator]:
    """Input/textarea/combobox by accessible label, aria-label, placeholder or data-qtip."""
    pat = as_pattern(label)
    for scope in active_scopes(page):
        loc = await first_visible([
            scope.get_by_label(pat),
            scope.get_by_role("combobox", name=pat),
            scope.get_by_role("textbox", name=pat),
            scope.get_by_placeholder(pat),
        ])
        if loc is not None:
            return loc
    return None


async def fill_field(page: Page, label: TextLike, value: str) -> None:
    loc = await find_field(page, label)
    if loc is None:
        raise LookupError(f"no visible field labelled {label!r}")
    await loc.fill(value)
    await loc.press("Tab")


async def wait_for_text(page: Page, text: TextLike, timeout_ms: int = 20_000,
                        poll_ms: int = 250) -> Locator:
    """Wait until text is visible in any frame (Ivanti loads panels asynchronously)."""
    elapsed = 0
    while elapsed <= timeout_ms:
        for frame in frames_of(page):
            loc = await first_visible([frame.get_by_text(as_pattern(text))])
            if loc is not None:
                return loc
        await page.wait_for_timeout(poll_ms)
        elapsed += poll_ms
    raise TimeoutError(f"text {text!r} not visible after {timeout_ms} ms")


# Data rows of a record grid only. HEAT also lays out its top menu bar with table rows, so a bare
# get_by_role("row") can return the menu bar (double-clicking its middle opened "Release").
GRID_ROWS = ("[role='grid'] [role='row']:has([role='gridcell']), "
             "tr.x-grid-row, .x-grid-item, .x-grid3-row")
GRID_CELLS = "[role='gridcell'], td"


async def first_grid_row(page: Page, timeout_ms: int = 10_000, has_text: Optional[str] = None,
                         poll_ms: int = 300) -> Optional[Locator]:
    """First visible data row of a record grid (any frame), waiting for the grid to load."""
    elapsed = 0
    while True:
        for frame in frames_of(page):
            rows = frame.locator(GRID_ROWS)
            if has_text:
                rows = rows.filter(has_text=has_text)
            loc = await first_visible([rows])
            if loc is not None:
                return loc
        if elapsed >= timeout_ms:
            return None
        await page.wait_for_timeout(poll_ms)
        elapsed += poll_ms


async def row_key(row: Locator) -> str:
    """First non-empty cell text of a grid row (usually the record number) for the step message."""
    for text in await row.locator(GRID_CELLS).all_inner_texts():
        if text.strip():
            return text.strip()[:60]
    return ""


async def open_grid_row(row: Locator) -> None:
    """Double-click a cell inside the row (never the row's centre, which may be off-grid)."""
    cell = row.locator(GRID_CELLS).filter(has_text=re.compile(r"\S")).first
    await (cell if await cell.count() else row).dblclick()


def any_text(*texts: str) -> re.Pattern[str]:
    return re.compile("|".join(re.escape(t) for t in texts), re.I)
