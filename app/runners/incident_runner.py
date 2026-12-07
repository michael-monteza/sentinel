"""Incident actions: create via agent workspace (blank form) or Self Service portal.

The rest of the incident lifecycle (view, assign, hold, resolve, close, task,
note, attachment, link CI) uses the generic ``ticket.*`` actions.
"""
from __future__ import annotations

from app.runners.action_registry import ActionContext, action
from app.runners.common_actions import confirm_created, open_workspace, save_record
from app.runners.runner_models import StepOutcome, utc_now
from app.runners.sr_runner import fill_form, is_portal, outcome_for, submit_portal_offering, verify_created
from app.runners.ui_helpers import any_text, click_text

INCIDENT_COLLECTION = "Incidents"
PORTAL_OFFERING = "Report New Incident"


@action("incident.create", description="Create an incident (blank form or Self Service portal)")
async def create_incident(ctx: ActionContext) -> StepOutcome:
    subject = ctx.marker_subject("incident")
    since = utc_now()
    overrides = {"Summary": subject, "Subject": subject, **(ctx.params.get("fields") or {})}
    if is_portal(ctx):
        offering = ctx.params.get("offering") or ctx.profile.get("incident_offering") or PORTAL_OFFERING
        report = await submit_portal_offering(ctx, offering, subject)
        ctx.state["incident"] = {"subject": subject}
        label = subject
    else:
        await open_workspace(ctx)
        await click_text(ctx.page, any_text("New Incident", "New"), qtip="New")
        report = await fill_form(ctx, "incident_new", overrides, new_record=True)
        outcome_for(report, "")                     # unfilled fields fail before Save is tried
        await save_record(ctx)                      # validation pop-ups fail the step here
        label = f"#{await confirm_created(ctx, 'incident', subject)} {subject}"
    checks = await verify_created(ctx, INCIDENT_COLLECTION, subject, since)
    ctx.state["incident"].update(checks)
    return outcome_for(report, f"incident created: {label}", **checks)
