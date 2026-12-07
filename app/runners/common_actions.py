"""Shared actions: login, workspace navigation, generic ticket operations, manual fallback.

Ticket actions work for any HEAT workspace (Incident, Service Request, ...) and
operate on the record this run created (``state[module]``) when there is one.
All locators come from ``ui_helpers`` (text / ARIA / data-qtip, never ExtJS ids).
"""
from __future__ import annotations

import re
from typing import Optional

from app.runners.action_registry import ActionContext, action
from app.runners.heat_forms import answer_dialogs, saved_record_number
from app.runners.heat_ui import active_role, choose_in_list, field_by_name, open_tab
from app.runners.intent_rules import WORKSPACES
from app.runners.page_ready import wait_app_ready
from app.runners.runner_models import StepOutcome
from app.runners.ui_helpers import (
    any_text, click_text, fill_field, find_clickable, find_field, first_grid_row, open_grid_row,
    row_key, wait_for_text,
)

HOLD_STATUSES = ("Waiting for Customer", "Waiting for 3rd Party", "On Hold")
SAVE = re.compile(r"^\s*save\s*$", re.I)
CONFIRM = re.compile(r"^\s*(ok|select|link)\s*$", re.I)   # buttons that confirm a pick dialog


def workspace_names(ctx: ActionContext) -> tuple[str, ...]:
    custom = (ctx.profile.get("workspaces") or {}).get(ctx.step.module or "")
    if custom:
        return tuple(custom) if isinstance(custom, list) else (custom,)
    return WORKSPACES.get(ctx.step.module or "", ())


async def open_workspace(ctx: ActionContext, names: Optional[tuple[str, ...]] = None) -> str:
    names = names or tuple(ctx.params.get("workspace", ())) or workspace_names(ctx)
    if not names:
        raise LookupError(f"no workspace known for module {ctx.step.module!r}")
    for name in names:   # reuse an open "<Name> Saved Search: ..." tab: each menu click adds a tab
        if await open_tab(ctx.page, re.compile(rf"^\s*{re.escape(name)}s?(\s+saved\s+search\b.*)?\s*$", re.I)):
            return name
    for name in names:
        loc = await find_clickable(ctx.page, re.compile(rf"^\s*{re.escape(name)}s?\s*$", re.I), qtip=name,
                                   timeout_ms=4000)
        if loc is not None:
            await loc.click()
            await ctx.page.wait_for_load_state("domcontentloaded")
            return name
    raise LookupError(f"workspace tab not found: {', '.join(names)}")


async def save_record(ctx: ActionContext) -> list[str]:
    """Click Save, then deal with what Ivanti pops up: validation errors fail the step; prompts
    such as 'Enter Notes for Customer' get a marker note. Returns the prompts answered."""
    await click_text(ctx.page, SAVE, qtip="Save")
    await ctx.page.wait_for_load_state("domcontentloaded")
    return await answer_dialogs(ctx.page, ctx.marker_subject("note"))


async def confirm_created(ctx: ActionContext, module: str, subject: str) -> str:
    """The new record's number once Ivanti really saved it; only then is it this run's record."""
    found = await saved_record_number(ctx.page)
    if found is None:
        raise AssertionError("Save did not create the record (its tab still reads 'New Record')")
    ctx.state[module] = {"subject": subject, "record_key": found[1]}
    return found[1]


async def open_current_record(ctx: ActionContext, own_only: bool = True) -> str:
    """Open this run's record (by marker subject) in the module workspace; for read-only steps
    (``own_only=False``) the first grid row will do. Steps that change a record never fall back to
    someone else's ticket. A record already open in a top tab ("Incident: 11186") is reused."""
    record = ctx.state.setdefault(ctx.step.module or "", {})
    if own_only and not record.get("subject"):
        raise LookupError("no record created by this run (the 'New' step did not succeed); "
                          "not changing an existing ticket")
    known = record.get("record_key")
    if known and await open_tab(ctx.page, re.compile(rf":\s*{re.escape(known)}\s*$")):
        await wait_app_ready(ctx.page, 4000)
        return f"record {known} (already open)"
    await open_workspace(ctx)
    subject: Optional[str] = record.get("subject")
    grid_ms = int(ctx.runner.session.step_timeout_s * 500)     # half the step budget
    row = None
    if subject:
        search = await find_field(ctx.page, any_text("Search", "Quick Search", "Find"))
        if search is not None:
            await search.fill(subject)
            await search.press("Enter")
        row = await first_grid_row(ctx.page, grid_ms, has_text=subject)
    if row is None and subject and own_only:
        raise LookupError(f"this run's record {subject!r} was not found in the workspace grid")
    own = row is not None
    if row is None:
        row = await first_grid_row(ctx.page, grid_ms)
    if row is None:
        raise LookupError("no record row visible in the workspace grid")
    key = await row_key(row)
    if own:            # remember only this run's record; never someone else's first row
        record["record_key"] = key or record.get("record_key")
    await open_grid_row(row)
    await ctx.page.wait_for_load_state("domcontentloaded")
    if own:
        return f"{subject} ({key or 'no id'})"
    note = f"; this run's record {subject!r} was not in the grid" if subject else ""
    return f"existing record {key or '(no id)'} - first grid row{note}"


@action("common.login", needs_session=False, description="Open target URL, log in, select role")
async def login(ctx: ActionContext) -> StepOutcome:
    await ctx.runner.relogin(ctx.step.role)   # clean session: a still-valid cookie skips the form
    wanted, shown = ctx.runner.current_role, await active_role(ctx.page)
    if shown and wanted and shown.lower() != wanted.lower():
        return StepOutcome("FAILED", f"signed in, but Ivanti shows role {shown!r}, not {wanted!r}: this user "
                           f"was not offered {wanted!r} (map it in the profile's roles to test as {shown!r})")
    return StepOutcome.passed(f"logged in as role {shown or wanted or '(default)'}")


@action("common.open_workspace", description="Open the module workspace tab")
async def workspace(ctx: ActionContext) -> StepOutcome:
    return StepOutcome.passed(f"workspace {await open_workspace(ctx)!r} opened")


@action("ticket.view", description="Open and display the run's ticket")
async def view(ctx: ActionContext) -> StepOutcome:
    return StepOutcome.passed(f"opened {await open_current_record(ctx, own_only=False)}")


@action("ticket.assign", description="Assign team and owner")
async def assign(ctx: ActionContext) -> StepOutcome:
    """Team / Owner are HEAT pick-lists (``OwnerTeam`` / ``Owner``): typing does not select, so pick
    from the list; values come from params or the profile's ``assignment``. Fails when either is
    empty after Save - an unassigned ticket is not a passed assignment step."""
    await open_current_record(ctx)
    defaults = ctx.profile.get("assignment") or {}
    shown = {}
    for label, name in (("Team", "OwnerTeam"), ("Owner", "Owner")):
        value = ctx.params.get(label.lower()) or defaults.get(label.lower())
        field = await field_by_name(ctx.page, name)
        if value and field is not None:
            await choose_in_list(ctx.page, field, (value,))
    await save_record(ctx)
    for label, name in (("Team", "OwnerTeam"), ("Owner", "Owner")):
        field = await field_by_name(ctx.page, name)
        shown[label] = (await field.input_value()).strip() if field is not None else ""
    missing = [k for k, v in shown.items() if not v]
    if missing:
        raise AssertionError(f"not assigned after Save: {', '.join(missing)} empty ({shown})")
    return StepOutcome.passed(f"assigned to team {shown['Team']!r}, owner {shown['Owner']!r} (saved)")


async def status_field(ctx: ActionContext):
    """HEAT's Status input (``x-frs-id-Status``), else any field labelled Status."""
    field = await field_by_name(ctx.page, "Status")
    field = field or await find_field(ctx.page, re.compile(r"^\s*status\b", re.I))
    if field is None:
        raise LookupError("Status field not found on the record form")
    return field


@action("ticket.add_note", description="Add a journal note")
async def add_note(ctx: ActionContext) -> StepOutcome:
    await open_current_record(ctx)
    await click_text(ctx.page, any_text("Notes", "Note"))
    await click_text(ctx.page, any_text("Add Note", "New Note", "New"))
    text = ctx.params.get("text") or ctx.marker_subject("note")
    await fill_field(ctx.page, any_text("Notes", "Note", "Summary"), text)
    await click_text(ctx.page, any_text("Add Note", "Save"))
    await wait_for_text(ctx.page, text, timeout_ms=10_000)
    return StepOutcome.passed("note added")


@action("ticket.add_attachment", description="Upload a small proof attachment")
async def add_attachment(ctx: ActionContext) -> StepOutcome:
    await open_current_record(ctx)
    path = ctx.runner.session.screenshots_dir / "sentinel_attachment.txt"
    path.write_text(f"{ctx.marker_subject('attachment')}\n", encoding="utf-8")
    attach = await find_clickable(ctx.page, re.compile(r"^\s*attach\s*$", re.I))   # SIT: Details, ATTACH
    if attach is None:
        await click_text(ctx.page, any_text("Attachment", "Attachments"))
    async with ctx.page.expect_file_chooser() as chooser:
        if attach is not None:
            await attach.click()
        else:
            await click_text(ctx.page, any_text("Add attachment", "New attachment", "Add", "Browse"))
    await (await chooser.value).set_files(str(path))
    await wait_for_text(ctx.page, path.name, timeout_ms=10_000)
    return StepOutcome.passed(f"attached {path.name}")


@action("manual.verify", needs_session=False, description="No automated handler: manual evidence")
async def manual(ctx: ActionContext) -> StepOutcome:
    return StepOutcome.info(f"No automated handler for '{ctx.step.title}'; manual verification required")
