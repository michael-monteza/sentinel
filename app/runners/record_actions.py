"""Actions on the run's own saved record: status changes, child tasks, asset links.

From run_20261206_215357 captures (SIT):
* Resolved / Closed make Resolution (rich text) and Cause Code (``x-frs-id-CauseCode``) required;
  saving without them raises "does not satisfy validation constraints".
* "+Task" opens a "New Task" ``.x-window`` in the record's frame (Summary *, Team *, Save, Cancel);
  the record's child tab then reads "TASK (n)".
* Assets link through Details -> Asset -> "LINK" (see ``heat_lookup``).
"""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import Locator, Page

from app.runners.action_registry import ActionContext, action
from app.runners.common_actions import (
    CONFIRM, HOLD_STATUSES, open_current_record, save_record, status_field,
)
from app.runners.dynamic_sr_filler import DEFAULT_TEXT
from app.runners.heat_forms import answer_dialogs, shown_on_record
from app.runners.heat_lookup import LINK, open_link_dialog, pick_in_window, search_window
from app.runners.heat_ui import choose_in_list, count_tab
from app.runners.page_ready import wait_app_ready
from app.runners.runner_models import StepOutcome
from app.runners.sr_runner import fill_form
from app.runners.ui_helpers import any_text, click_text, find_field, first_grid_row, first_visible, frames_of

TASK_TAB = re.compile(r"^\s*task\s*\((\d+)\)\s*$", re.I)


def _fill_errors(report) -> None:
    if report.errors:
        raise AssertionError(f"could not fill: {'; '.join(report.errors)}")


@action("ticket.set_status", description="Change ticket status and save")
async def set_status(ctx: ActionContext) -> StepOutcome:
    await open_current_record(ctx)
    wanted = ctx.params.get("status", "")
    candidates = HOLD_STATUSES if wanted == "hold" else (wanted,)
    value = await choose_in_list(ctx.page, await status_field(ctx), candidates)
    await ctx.page.wait_for_timeout(1000)       # HEAT marks fields required for the new status
    text = ctx.params.get("resolution") or f"{DEFAULT_TEXT} - {ctx.marker_subject(value.lower())}"

    async def fill_required():
        found = await fill_form(ctx, f"{ctx.step.module or 'ticket'}_status", {"Resolution": text},
                                track_drift=False, rich_text=text, use_defaults=False)
        _fill_errors(found)
        return found
    report = await fill_required()
    try:
        await save_record(ctx)
    except AssertionError as e:
        # run_20261207_093126: Resolved's Resolution / Cause Code were not yet marked required when
        # the form was scanned 1 s after the status change; Save named them. Fill and save once more.
        if "may not be empty" not in str(e):
            raise
        report = await fill_required()
        await save_record(ctx)
    await wait_app_ready(ctx.page, 4000)
    shown = (await (await status_field(ctx)).input_value()).strip()
    if shown.lower() != value.lower():
        raise LookupError(f"Status shows {shown!r} after Save, expected {value!r} (save rejected?)")
    filled = ", ".join(f.label for f in report.filled if f.label.lower() != "status")
    return StepOutcome.passed(f"status set to {value} (confirmed after save)"
                              + (f"; filled {filled}" if filled else ""))


async def _task_window(page: Page, timeout_ms: int = 15_000) -> Optional[Locator]:
    elapsed = 0
    while elapsed <= timeout_ms:
        for frame in frames_of(page):
            try:
                win = await first_visible([frame.locator(".x-window:visible").filter(has_text="New Task")])
            except Exception:  # noqa: BLE001 - detached frame
                continue
            if win is not None:
                return win
        await page.wait_for_timeout(250)
        elapsed += 250
    return None


async def _task_count(page: Page) -> Optional[int]:
    for frame in frames_of(page):
        try:
            texts = await frame.locator("a.x-flex-tab-right, [role='tab']").all_inner_texts()
        except Exception:  # noqa: BLE001
            continue
        for t in texts:
            m = TASK_TAB.match(t)
            if m:
                return int(m.group(1))
    return None


async def _close_window(win: Locator) -> None:
    try:
        if await win.is_visible():
            await win.get_by_role("button", name=re.compile(r"^\s*cancel\s*$", re.I)).first.click(timeout=3000)
    except Exception:  # noqa: BLE001 - best effort
        pass


@action("ticket.create_task", description="Create a child task")
async def create_task(ctx: ActionContext) -> StepOutcome:
    await open_current_record(ctx)
    before = await _task_count(ctx.page) or 0
    await click_text(ctx.page, any_text("+Task", "New Task", "Add Task"))   # record toolbar button
    win = await _task_window(ctx.page)
    if win is None:
        raise LookupError("+Task opened no 'New Task' window")
    summary = ctx.marker_subject("task")
    try:
        _fill_errors(await fill_form(ctx, f"{ctx.step.module or 'ticket'}_task", {"Summary": summary},
                                     scope=win, track_drift=False, use_defaults=False))
        await win.get_by_role("button", name=re.compile(r"^\s*save\s*$", re.I)).first.click()
        await answer_dialogs(ctx.page, ctx.marker_subject("task note"))
    except Exception:
        await _close_window(win)                 # never leave the window over the next step
        raise
    if not await _wait_hidden(win, 10_000):
        raise AssertionError("the New Task window stayed open after Save")
    await save_record(ctx)                       # the task row stays 'dirty' until the ticket is saved
    if not await _saved_task_row(ctx.page, summary, 10_000):
        raise AssertionError(f"task {summary!r} not saved: no clean row in the TASK grid")
    count = await _task_count(ctx.page)
    return StepOutcome.passed(f"task created (TASK tab {before} -> {count}): {summary}", task_subject=summary)


async def _wait_hidden(win: Locator, timeout_ms: int) -> bool:
    for _ in range(timeout_ms // 250):
        if not await win.is_visible():
            return True
        await win.page.wait_for_timeout(250)
    return False


async def _saved_task_row(page: Page, summary: str, timeout_ms: int) -> bool:
    """A TASK grid row with our summary, without HEAT's unsaved marker ``x-grid3-dirty-row``
    (run_20261206_220941: the row showed up dirty while nothing had been stored)."""
    for _ in range(timeout_ms // 500):
        for frame in frames_of(page):
            try:
                rows = frame.locator(".x-grid3-row:visible").filter(has_text=summary)
                for i in range(await rows.count()):
                    if "x-grid3-dirty-row" not in (await rows.nth(i).get_attribute("class") or ""):
                        return True
            except Exception:  # noqa: BLE001 - frame redrawn
                continue
        await page.wait_for_timeout(500)
    return False


@action("ticket.link_ci", description="Link a configuration item to the ticket")
async def link_ci(ctx: ActionContext) -> StepOutcome:
    await open_current_record(ctx)
    ci = ctx.params.get("ci")
    if await open_link_dialog(ctx.page):     # SIT: Details tab, "Asset" section, LINK -> search window
        win = await search_window(ctx.page, 12_000)
        if win is None:
            raise LookupError("LINK opened no search window")
        picked = await pick_in_window(ctx.page, win, ci, note=ctx.runner.info)
        await save_record(ctx)               # like tasks, the link may stay pending until the ticket is saved
        name = (ci or picked.split(" / ")[-1]).strip()
        await ctx.runner.info(f"ticket saved; looking for {name!r} on the record")
        if not await shown_on_record(ctx.page, name):
            raise AssertionError(f"asset {name!r} is not shown on the record after saving: the link was not stored")
        return StepOutcome.passed(f"asset {picked} linked (ticket saved)")
    # other layouts: child tab "Configuration Item (0)"; the count keeps the top menu's "CI" from matching
    await click_text(ctx.page, count_tab("Configuration Item", "Configuration Items", "CI", "CIs"))
    await click_text(ctx.page, LINK)
    if ci:
        search = await find_field(ctx.page, any_text("Search", "Find"))
        if search is not None:
            await search.fill(ci)
            await search.press("Enter")
    row = await first_grid_row(ctx.page, int(ctx.runner.session.step_timeout_s * 500))
    if row is None:
        raise LookupError("no CI rows offered for linking")
    await row.click()
    await click_text(ctx.page, CONFIRM)
    return StepOutcome.passed(f"CI linked ({ci or 'first available'})")
