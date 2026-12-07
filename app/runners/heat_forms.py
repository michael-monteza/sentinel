"""HEAT record forms, from live page captures (run_20261206_210402_8720).

* the record form lives in an iframe; its inputs carry ``frsqa_fname="<FieldName>"``
* rich-text fields (Description) are editors in their own child iframe
* Save can raise ExtJS windows (``.x-window``): an "Information" window listing validation
  errors, or a prompt (``.x-prompt-popup-win``) such as "Enter Notes for Customer"
* a saved record shows "<Module>: <number> (<Status>)" in its header; an unsaved one keeps
  the top tab "<Module>: New Record"
"""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import Frame, Page

from app.runners.ui_helpers import first_visible, frames_of

FIELDS = "input[frsqa_fname], textarea[frsqa_fname]"
WINDOWS = ".x-window:visible"
REJECTED = re.compile(r"not satisfy|validation|may not be empty|error|failed|denied", re.I)
HEADING = re.compile(r"^\s*([A-Za-z][\w ]*?)\s*:\s*(\d+)\s*\(", re.M)

MARK_RTE_JS = r"""
() => [...document.querySelectorAll('iframe')].map((f, i) => {
  const r = f.getBoundingClientRect(); const row = f.closest('td.x-frs-form-item-cell, td');
  const tr = row && row.parentElement;
  const required = !!(tr && tr.querySelector('.x-frs-required-icon, .x-frs-invalid-icon'));
  let empty = false;
  try { const b = f.contentDocument && f.contentDocument.body;
        empty = !!b && (b.isContentEditable || f.contentDocument.designMode === 'on') && !b.innerText.trim(); }
  catch (e) {}
  const key = 'rte' + i; f.setAttribute('data-sentinel-rte', key);
  return { key, required, empty, visible: r.width > 20 && r.height > 20 };
}).filter(x => x.required && x.empty && x.visible).map(x => x.key)
"""


async def form_frame(page: Page) -> Optional[Frame]:
    """The frame showing the most visible record fields (the active record form)."""
    best, best_count = None, 0
    for frame in frames_of(page):
        try:
            count = await frame.locator(FIELDS).filter(visible=True).count()
        except Exception:  # noqa: BLE001 - detached frame
            continue
        if count > best_count:
            best, best_count = frame, count
    return best


async def wait_new_record_form(page: Page, timeout_ms: int = 10_000, min_fields: int = 1) -> Optional[Frame]:
    """After clicking New: wait until the 'New Record' tab is open and its form has drawn its fields.
    (Filling straight after the click found no form, so an empty record was saved.)"""
    new_tab = page.main_frame.locator("a.x-tab-right").filter(has_text=re.compile(r"new\s+record", re.I))
    elapsed = 0
    while True:
        if await first_visible([new_tab]) is not None:
            frame = await form_frame(page)
            if frame is not None and await frame.locator(FIELDS).filter(visible=True).count() >= min_fields:
                await page.wait_for_timeout(500)           # let ExtJS finish wiring the editors
                return frame
        if elapsed >= timeout_ms:
            return None
        await page.wait_for_timeout(250)
        elapsed += 250


async def fill_required_rich_text(frame: Frame, text: str) -> int:
    """Type into empty required rich-text editors (e.g. Description); returns how many."""
    keys = await frame.evaluate(MARK_RTE_JS)
    for key in keys:
        await frame.frame_locator(f"iframe[data-sentinel-rte='{key}']").locator("body").fill(text)
    return len(keys)


async def _visible_window(page: Page):
    for frame in frames_of(page):
        loc = await first_visible([frame.locator(WINDOWS)])
        if loc is not None:
            return loc
    return None


async def answer_dialogs(page: Page, note: str, rounds: int = 3, wait_ms: int = 1500) -> list[str]:
    """Deal with windows Save raises. Validation/errors -> AssertionError with their text;
    prompts with an empty text box get ``note`` and OK. Returns what was answered."""
    answered: list[str] = []
    for _ in range(rounds):
        await page.wait_for_timeout(wait_ms)
        win = await _visible_window(page)
        if win is None:
            return answered
        text = " ".join((await win.inner_text()).split())[:400]
        box = await first_visible([win.locator("textarea, input[type='text']")])
        ok = await first_visible([win.get_by_role("button", name=re.compile(r"^\s*ok\s*$", re.I))])
        if box is None and REJECTED.search(text):
            if ok is not None:
                await ok.click()
            raise AssertionError(f"Ivanti rejected the save: {text}")
        if box is not None and not (await box.input_value()).strip():
            await box.fill(note)
        if ok is None:
            raise AssertionError(f"Ivanti shows a window Sentinel cannot answer: {text}")
        await ok.click()
        answered.append(text[:120])
    return answered


async def saved_record_number(page: Page, timeout_ms: int = 6000) -> Optional[tuple[str, str]]:
    """(module, number) once the record is saved. A new record shows its number in the header
    before saving, so the proof is the top tab being renamed from 'New Record' to that number."""
    elapsed = 0
    while True:
        found = await _header_number(page)
        if found is not None:
            tab = page.main_frame.locator("a.x-tab-right").filter(
                has_text=re.compile(rf":\s*{re.escape(found[1])}\s*$"))
            if await first_visible([tab]) is not None:
                return found
        if elapsed >= timeout_ms:
            return None
        await page.wait_for_timeout(500)
        elapsed += 500


async def _header_number(page: Page) -> Optional[tuple[str, str]]:
    frame = await form_frame(page)
    if frame is None:
        return None
    try:
        text = await frame.evaluate("() => document.body.innerText")
    except Exception:  # noqa: BLE001
        return None
    match = HEADING.search(text or "")
    return (match.group(1), match.group(2)) if match else None


OPEN_WINDOWS = ".x-link-search-advanced-window:visible, .x-window:visible"
CANCEL = re.compile(r"^\s*cancel\s*$", re.I)


async def dismiss_windows(page: Page, rounds: int = 3) -> int:
    """Close windows a failed step left open (Cancel / close tool / Escape) so the next step is not
    blocked: run_20261206_224122's timed-out LINK window sat over the Create Task step."""
    closed = 0
    for _ in range(rounds):
        win = None
        for frame in frames_of(page):
            try:
                win = await first_visible([frame.locator(OPEN_WINDOWS)])
            except Exception:  # noqa: BLE001
                continue
            if win is not None:
                break
        if win is None:
            break
        btn = await first_visible([win.get_by_role("button", name=CANCEL), win.get_by_text(CANCEL),
                                   win.locator(".x-tool-close")])
        try:
            if btn is None:
                raise LookupError
            await btn.click(timeout=3000)
        except Exception:  # noqa: BLE001
            await page.keyboard.press("Escape")
        await page.wait_for_timeout(600)
        closed += 1
    return closed


async def shown_on_record(page: Page, text: str, timeout_ms: int = 8000) -> bool:
    """True once ``text`` is visible on the record (outside any window), e.g. a linked asset name."""
    pattern = re.compile(re.escape(text.strip()), re.I)
    for _ in range(max(1, timeout_ms // 500)):
        for frame in frames_of(page):
            try:
                hits = frame.locator(".x-grid3-cell-inner, a, span, div.x-frs-form-text").filter(has_text=pattern)
                if await first_visible([hits]):   # pick_in_window already closed the window
                    return True
            except Exception:  # noqa: BLE001 - detached frame
                continue
        await page.wait_for_timeout(500)
    return False
