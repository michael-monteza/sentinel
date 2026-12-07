"""Higher-level Ivanti operations built on ``IvantiClient``.

Collection and field names marked *unverified* follow Ivanti's documented OData
naming (``Journal#Email`` -> ``Journal__Emails``) but were not confirmed live in
``rosetta/FINDINGS.md``; they are parameters so a profile can override them.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Optional, Union

from app.core.ivanti_api import (
    MAX_PAGE, IvantiClient, IvantiError, IvantiRetryable, odata_str,
)
from app.core.ivanti_config import IvantiConfig

log = logging.getLogger(__name__)

TEMPLATE_PARAMS = "ServiceReqTemplateParams"   # rules: ParentLink_RecID eq '<offering RecId>'
OFFERINGS = "ServiceReqTemplates"              # unverified
JOURNAL_EMAIL = "Journal__Emails"              # unverified (Journal#Email)
AUTO_TEST_MARKER = "[AUTO-TEST]"
_PARAM_NAME_KEYS = ("DisplayName", "Name", "ParameterName", "Label")


def open_client(cfg: Optional[IvantiConfig], **kw) -> Optional[IvantiClient]:
    """Graceful fallback: ``None`` when no API credentials were supplied (UI-only run)."""
    if cfg is None or not cfg.has_credentials:
        log.info("No Ivanti API credentials: API checks disabled, running UI-only.")
        return None
    return IvantiClient(cfg, **kw)


# ---------------------------------------------------------------- guarded create
async def guarded_create(client: IvantiClient, collection: str, payload: dict,
                         match_field: str, match_value: str) -> tuple[str, dict]:
    """POST is not idempotent. After a retryable failure, search by a unique match key before
    POSTing again, in case Ivanti stored the record before the error reached us.
    Returns ("created" | "matched", record)."""
    for attempt in range(client.cfg.max_retries + 1):
        try:
            return "created", await client.create(collection, payload)
        except IvantiRetryable as e:
            if attempt == client.cfg.max_retries:
                raise
            wait = client.backoff_seconds(attempt)
            log.warning("create %s failed (%s); re-checking %s before retry in %.1fs",
                        collection, e, match_field, wait)
            await client.sleep(wait)
            hits = await client.search(collection, match_field, match_value)
            if len(hits) > 1:
                raise IvantiError(f"ambiguous match after failed create: {len(hits)} records")
            if hits:
                return "matched", hits[0]
    raise IvantiError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------- service request templates
@dataclass(frozen=True)
class TemplateParam:
    name: str
    required: bool = False
    type: str = ""
    raw: dict = field(default_factory=dict, compare=False, repr=False)


async def find_offering(client: IvantiClient, name: str, collection: str = OFFERINGS) -> Optional[dict]:
    hits = await client.search(collection, "Name", name, select="RecId,Name")
    return hits[0] if hits else None


async def fetch_template_params(client: IvantiClient, offering_recid: str,
                                collection: str = TEMPLATE_PARAMS) -> list[TemplateParam]:
    """All parameters of a Request Offering (paged; HTTP 204 -> [])."""
    rows = await client.query_all(collection, f"ParentLink_RecID eq {odata_str(offering_recid)}")
    params: list[TemplateParam] = []
    for row in rows:
        name = next((str(row[k]) for k in _PARAM_NAME_KEYS if row.get(k)), "")
        if not name:
            continue
        required = str(row.get("Required", row.get("IsRequired", ""))).lower() in ("true", "1", "yes")
        params.append(TemplateParam(name, required, str(row.get("Type", row.get("ParamType", ""))), row))
    return params


# ---------------------------------------------------------------- validation picklists
async def picklist_values(client: IvantiClient, collection: str, value_field: str,
                          filter_: Optional[str] = None, max_records: int = 500) -> list[str]:
    """Distinct non-empty values of a validation list business object, in server order."""
    rows = await client.query_all(collection, filter_, select=f"RecId,{value_field}",
                                  max_records=max_records)
    seen: dict[str, None] = {}
    for row in rows:
        value = str(row.get(value_field) or "").strip()
        if value:
            seen.setdefault(value, None)
    return list(seen)


async def is_valid_pick(client: IvantiClient, collection: str, value_field: str, value: str) -> bool:
    return bool(await client.search(collection, value_field, value, top=1))


# ---------------------------------------------------------------- Journal#Email
@dataclass
class EmailCheck:
    found: bool
    emails: list[dict]
    attempts: int


def _created_at(row: dict) -> Optional[datetime]:
    raw = row.get("CreatedDateTime")
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt


async def verify_journal_email(client: IvantiClient, parent_recid: str, *,
                               subject_contains: Optional[str] = None,
                               since: Optional[datetime] = None, timeout: float = 30.0,
                               poll_interval: float = 3.0, collection: str = JOURNAL_EMAIL,
                               ) -> EmailCheck:
    """Poll Journal#Email rows linked to a ticket until a matching outgoing email appears."""
    deadline = time.monotonic() + timeout
    attempts = 0
    while True:
        attempts += 1
        rows = await client.query(collection, f"ParentLink_RecID eq {odata_str(parent_recid)}",
                                  top=MAX_PAGE, orderby="CreatedDateTime desc")
        matches = [r for r in rows if _email_matches(r, subject_contains, since)]
        if matches or time.monotonic() >= deadline:
            return EmailCheck(bool(matches), matches, attempts)
        await client.sleep(poll_interval)


def _email_matches(row: dict, subject_contains: Optional[str], since: Optional[datetime]) -> bool:
    if subject_contains and subject_contains.lower() not in str(row.get("Subject", "")).lower():
        return False
    if since is not None:
        created = _created_at(row)
        if created is None:
            return False
        if (created.tzinfo is None) != (since.tzinfo is None):
            created, since = created.replace(tzinfo=None), since.replace(tzinfo=None)
        if created < since:
            return False
    return True


# ---------------------------------------------------------------- marker-scoped cleanup
class CleanupRefused(IvantiError):
    pass


@dataclass
class CleanupResult:
    found: list[dict] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    already_gone: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    rounds: int = 0


def _marker_filter(marker_field: str, marker: str, mode: str) -> str:
    if mode == "eq":
        return f"{marker_field} eq {odata_str(marker)}"
    return f"startswith({marker_field},{odata_str(marker)})"   # unverified on HEAT


def _marked(rows: list[dict], marker_field: str, marker: str, mode: str) -> list[dict]:
    """Client-side re-check: never trust the server filter alone."""
    def ok(v: object) -> bool:
        text = str(v or "")
        return text == marker if mode == "eq" else text.startswith(marker)
    return [r for r in rows if r.get("RecId") and ok(r.get(marker_field))]


Confirm = Callable[[list[dict]], Union[bool, Awaitable[bool]]]


async def cleanup_marked(client: IvantiClient, collection: str, marker_field: str,
                         marker: str = AUTO_TEST_MARKER, *, dry_run: bool, confirm: Confirm,
                         mode: str = "eq", max_records: int = 2000) -> CleanupResult:
    """Delete ONLY records whose marker field matches, after confirm() approves the full list.
    Listing pages with $skip; deleting re-queries the first 100 marked records (no $skip)."""
    if mode not in ("eq", "startswith"):
        raise CleanupRefused(f"unknown marker mode {mode!r}")
    if len(marker.strip()) < 4:
        raise CleanupRefused("marker too short/empty - refusing to delete anything")
    filt = _marker_filter(marker_field, marker, mode)
    select = f"RecId,{marker_field}"
    res = CleanupResult()
    res.found = _marked(await client.query_all(collection, filt, select, max_records),
                        marker_field, marker, mode)
    if len(res.found) > max_records:
        raise CleanupRefused(f"more than {max_records} records match {marker_field} - refusing")
    if dry_run or not res.found:
        return res
    approved = confirm(res.found)
    if asyncio.iscoroutine(approved):
        approved = await approved
    if not approved:
        log.warning("cleanup cancelled - nothing deleted")
        return res
    known = {r["RecId"] for r in res.found}
    while res.rounds <= max_records // MAX_PAGE + 5:   # hard stop - never loop forever
        res.rounds += 1
        attempted = set(res.deleted) | set(res.already_gone) | {rid for rid, _ in res.failed}
        page = _marked(await client.query(collection, filt, select, MAX_PAGE), marker_field, marker, mode)
        todo = [r for r in page if r["RecId"] not in attempted]
        if not todo:
            break
        for r in todo:
            rid = r["RecId"]
            if rid not in known:
                res.found.append(r)
                known.add(rid)
            try:
                (res.deleted if await client.delete(collection, rid) else res.already_gone).append(rid)
            except IvantiError as e:
                res.failed.append((rid, str(e)))
                log.error("delete %s failed: %s", rid, e)
    return res
