"""IT Asset Management (Configuration Item) actions and the desktop-only EPM handler."""
from __future__ import annotations

import re
import sys

from app.runners.action_registry import ActionContext, action
from app.runners.common_actions import (
    CONFIRM, confirm_created, open_current_record, open_workspace, save_record, status_field,
)
from app.runners.heat_lookup import LINK, open_link_dialog, pick_in_window, search_window
from app.runners.heat_ui import choose_in_list, count_tab
from app.runners.runner_models import StepOutcome
from app.runners.sr_runner import fill_form, outcome_for
from app.runners.ui_helpers import any_text, click_text, fill_field, find_field

CI_COLLECTION = "CIs"


@action("itam.create_ci", description="Create a Configuration Item of the configured CI type")
async def create_ci(ctx: ActionContext) -> StepOutcome:
    ci_type = ctx.params.get("ci_type") or (ctx.profile.get("itam") or {}).get("ci_type", "Computer")
    name = ctx.marker_subject("ci")
    await open_workspace(ctx)
    await click_text(ctx.page, any_text("New"), qtip="New")
    await click_text(ctx.page, re.compile(rf"^\s*{re.escape(ci_type)}\s*$", re.I))
    report = await fill_form(ctx, f"ci_{ci_type}", {"Name": name, "Asset Tag": name,
                                                    **(ctx.params.get("fields") or {})}, new_record=True)
    outcome_for(report, "")                         # unfilled fields fail before Save is tried
    await save_record(ctx)
    await confirm_created(ctx, "itam", name)
    ctx.state["itam"]["ci_type"] = ci_type
    if ctx.api is not None:
        hits = await ctx.api.search(CI_COLLECTION, "Name", name, select="RecId,Name")
        if not hits:
            raise AssertionError(f"CI {name!r} not found via API after save")
        ctx.state["itam"]["recid"] = hits[0]["RecId"]
    return outcome_for(report, f"{ci_type} CI created: {name}", ci_type=ci_type)


@action("itam.view_ci", description="Search/filter the CI workspace and open a CI")
async def view_ci(ctx: ActionContext) -> StepOutcome:
    opened = await open_current_record(ctx, own_only=False)
    return StepOutcome.passed(f"CI opened: {opened}")


@action("itam.update_ci", description="Change CI status / location and save")
async def update_ci(ctx: ActionContext) -> StepOutcome:
    await open_current_record(ctx)
    status = ctx.params.get("status", "In Use")
    await choose_in_list(ctx.page, await status_field(ctx), (status,))
    if ctx.params.get("location"):
        await fill_field(ctx.page, re.compile(r"location", re.I), ctx.params["location"])
    await save_record(ctx)
    return StepOutcome.passed(f"CI status set to {status}")


@action("itam.link_ci", description="Link this run's CI from an Incident / Service Request")
async def link_ci(ctx: ActionContext) -> StepOutcome:
    ci = ctx.state.get("itam", {}).get("subject") or ctx.params.get("ci")
    ticket_module = "incident" if "incident" in ctx.state else "service_request"
    ctx.step.module = ticket_module          # operate on the ticket workspace
    try:
        await open_current_record(ctx)
    finally:
        ctx.step.module = "itam"
    if await open_link_dialog(ctx.page):     # SIT: Details tab, Asset section, LINK
        win = await search_window(ctx.page, 12_000)
        if win is None:
            raise LookupError("LINK opened no search window")
        picked = await pick_in_window(ctx.page, win, ci)
        await save_record(ctx)               # the link may stay pending until the ticket is saved
        return StepOutcome.passed(f"CI {picked} linked to {ticket_module} (ticket saved)")
    await click_text(ctx.page, count_tab("Configuration Item", "Configuration Items", "Associated Items",
                                         "CI", "CIs"))   # child tab; never the top menu's "CI"
    await click_text(ctx.page, LINK)
    if ci:
        search = await find_field(ctx.page, any_text("Search", "Find"))
        if search is not None:
            await search.fill(ci)
            await search.press("Enter")
    await click_text(ctx.page, CONFIRM)
    return StepOutcome.passed(f"CI {ci or '(first)'} linked to {ticket_module}")


def is_linux_host(platform: str = sys.platform) -> bool:
    return platform.startswith("linux")


@action("epm.desktop", needs_session=False, desktop_only=True,
        description="Ivanti EPM desktop console step (Windows-only, not browser-automatable)")
async def epm_desktop(ctx: ActionContext) -> StepOutcome:
    return StepOutcome.info(
        f"EPM desktop console step '{ctx.step.title}' requires the Windows EPM console; "
        "manual evidence required")
