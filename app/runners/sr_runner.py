"""Service Request actions: agent-workspace creation and Self Service catalog offerings.

The Request Offering form is never hardcoded: ``DynamicFormFiller`` discovers the
visible fields, applies ``sr_overrides.json`` / profile overrides first, fills the
remaining mandatory ones, follows cascades, and raises SCHEMA_DRIFT on change.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from app.core import ivanti_ops
from app.runners.action_registry import ActionContext, action
from app.runners.common_actions import confirm_created, open_workspace, save_record
from app.runners.dynamic_sr_filler import (
    DEFAULT_TEXT, DynamicFormFiller, FillReport, SchemaDrift, load_overrides, norm_label, OverrideSet,
)
from app.runners.heat_forms import fill_required_rich_text, form_frame, wait_new_record_form
from app.runners.heat_lookup import signed_in_name
from app.runners.form_driver import PlaywrightFormDriver
from app.runners.roles import detect_role_key
from app.runners.runner_models import StepOutcome, make_event, utc_now
from app.runners.ui_helpers import ACTIVE_PANEL, any_text, click_text, find_clickable, find_field

log = logging.getLogger(__name__)

SR_COLLECTION = "ServiceReqs"
NEXT_BUTTONS = ("Skip & Continue", "Continue", "Next")
SUBMIT_BUTTONS = ("Review & Submit", "Submit", "Save")


def is_portal(ctx: ActionContext) -> bool:
    return (ctx.step.role_key or detect_role_key(ctx.step.sheet, ctx.step.role)) == "self_service"


async def fill_form(ctx: ActionContext, offering: str, overrides: Optional[dict] = None,
                    api_params: Optional[list[str]] = None, new_record: bool = False,
                    scope=None, track_drift: bool = True, rich_text: Optional[str] = None,
                    use_defaults: bool = True) -> FillReport:
    """Run the dynamic filler on the active panel; SCHEMA_DRIFT is emitted as telemetry.
    ``new_record``: just clicked New in an agent workspace - wait for that form to draw first,
    and fail when it has no fields (an empty form must never be saved).
    ``scope``: fill only inside this locator (e.g. HEAT's 'New Task' window).
    ``track_drift=False``: record forms after a status change - no SCHEMA_DRIFT telemetry.
    ``use_defaults=False``: only ``overrides``, not sr_overrides.json (edits of a saved record must
    not rewrite its Summary / Urgency / Impact)."""
    async def on_drift(drift: SchemaDrift) -> None:
        ctx.state.setdefault("schema_drift", []).append(drift.model_dump())
        await ctx.runner.emit(make_event(ctx.run_id, ctx.step.meta, "SCHEMA_DRIFT",
                                         f"{offering}: {drift.summary()}"))

    frame = None
    if scope is None and new_record:                           # HEAT draws record forms inside an iframe, late
        frame = await wait_new_record_form(ctx.page, int(ctx.runner.session.step_timeout_s * 400))
    elif scope is None:
        frame = await form_frame(ctx.page)
    if frame is not None:
        scope = frame.locator("body")
    if scope is None:
        panel = ctx.page.locator(ACTIVE_PANEL).last
        scope = panel if await panel.count() else None
    session = ctx.runner.session
    merged = load_overrides(offering, session.sr_overrides_path, overrides) if use_defaults else \
        OverrideSet(fields={norm_label(k): str(v) for k, v in (overrides or {}).items()})
    if new_record and merged.value_for("Customer") is None:   # lookup: the signed-in user by default
        who = (getattr(ctx, "profile", None) or {}).get("default_customer") or await signed_in_name(ctx.page)
        if who:
            merged.fields[norm_label("Customer")] = who
    filler = DynamicFormFiller(
        PlaywrightFormDriver(ctx.page, scope), offering, session.base_url,
        overrides=merged, snapshots_dir=session.snapshots_dir, on_drift=on_drift if track_drift else None)
    report = await filler.fill(api_params)
    if not track_drift:
        report.drift = None
    if new_record and not report.final_fields:
        raise LookupError("the New record form showed no fields to fill (form did not open?)")
    if frame is not None:                    # required rich-text editors (Description)
        text = rich_text or merged.value_for("Description") or f"{DEFAULT_TEXT} - {ctx.marker_subject('description')}"
        if await fill_required_rich_text(frame, text):
            log.info("filled required rich-text field(s) for %s", offering)
    return report


async def offering_api_params(ctx: ActionContext, offering: str) -> Optional[list[str]]:
    """ServiceReqTemplateParams names when API credentials exist (else None = UI-only)."""
    if ctx.api is None:
        return None
    found = await ivanti_ops.find_offering(ctx.api, offering)
    if not found:
        return None
    return [p.name for p in await ivanti_ops.fetch_template_params(ctx.api, found["RecId"])]


async def submit_portal_offering(ctx: ActionContext, offering: str, subject: str) -> FillReport:
    """Self Service: catalog -> offering -> (fill, Continue)* -> Review & Submit."""
    await click_text(ctx.page, any_text("Service Catalog", "Catalog"))
    search = await find_field(ctx.page, any_text("Search", "Find"))
    if search is not None:
        await search.fill(offering)
        await search.press("Enter")
    await click_text(ctx.page, re.compile(re.escape(offering), re.I))
    api_params = await offering_api_params(ctx, offering)
    report = FillReport()
    for _page in range(6):   # multi-page offerings: fill, continue, until submit is offered
        part = await fill_form(ctx, offering, {"Summary": subject, "Subject": subject}, api_params)
        report.filled += part.filled
        report.errors += part.errors
        report.drift = part.drift or report.drift
        submit = await find_clickable(ctx.page, any_text(*SUBMIT_BUTTONS))
        if submit is not None:
            await submit.click()
            await ctx.page.wait_for_load_state("domcontentloaded")
            return report
        nxt = await find_clickable(ctx.page, any_text(*NEXT_BUTTONS))
        if nxt is None:
            break
        await nxt.click()
    raise LookupError(f"no Submit/Continue button found for offering {offering!r}")


async def verify_created(ctx: ActionContext, collection: str, subject: str, since) -> dict:
    """API check of the created record + its Journal#Email, when credentials exist."""
    if ctx.api is None:
        return {"api": "skipped (no credentials)"}
    hits = await ctx.api.search(collection, "Subject", subject, select="RecId,Subject")
    if not hits:
        raise AssertionError(f"record {subject!r} not found in {collection} via API")
    recid = hits[0]["RecId"]
    email = await ivanti_ops.verify_journal_email(ctx.api, recid, since=since,
                                                  timeout=float(ctx.params.get("email_timeout", 10)))
    require = bool((ctx.profile.get("execution") or {}).get("require_email_notification"))
    if require and not email.found:
        raise AssertionError(f"no Journal#Email for {subject!r} (RecId {recid})")
    return {"recid": recid, "email_found": email.found}


def outcome_for(report: FillReport, message: str, **data) -> StepOutcome:
    data.update(filled=len(report.filled), fill_errors=report.errors)
    if report.drift is not None and report.drift.has_drift:
        return StepOutcome("SCHEMA_DRIFT", f"{message}; schema drift: {report.drift.summary()}", data)
    if report.errors:
        raise AssertionError(f"could not fill: {'; '.join(report.errors)}")
    return StepOutcome.passed(message, **data)


@action("sr.create", description="Create a Service Request (agent workspace or Self Service catalog)")
async def create_sr(ctx: ActionContext) -> StepOutcome:
    subject = ctx.marker_subject("service request")
    offering = ctx.params.get("offering") or ctx.profile.get("default_offering") or ""
    since = utc_now()
    if is_portal(ctx):
        if not offering:
            raise LookupError("no Request Offering configured (params.offering / profile.default_offering)")
        report = await submit_portal_offering(ctx, offering, subject)
    else:
        await open_workspace(ctx)
        await click_text(ctx.page, any_text("New Service Request", "New"), qtip="New")
        if offering:
            await click_text(ctx.page, re.compile(re.escape(offering), re.I))
        report = await fill_form(ctx, offering or "service_request_new",
                                 {"Summary": subject, "Subject": subject},
                                 await offering_api_params(ctx, offering) if offering else None,
                                 new_record=True)
        outcome_for(report, "")                     # unfilled fields fail before Save is tried
        await save_record(ctx)
        await confirm_created(ctx, "service_request", subject)
    if is_portal(ctx):                              # portal: no record tab to confirm here
        ctx.state["service_request"] = {"subject": subject}
    checks = await verify_created(ctx, SR_COLLECTION, subject, since)
    ctx.state["service_request"].update(checks)
    label = ctx.state["service_request"].get("record_key")
    return outcome_for(report, f"service request created: {'#' + label + ' ' if label else ''}{subject}", **checks)
