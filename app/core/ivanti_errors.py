"""Ivanti error types and response classification (confirmed quirks: rosetta/FINDINGS.md)."""
from __future__ import annotations

import re

import httpx


class IvantiError(RuntimeError):
    pass


class IvantiNotFound(IvantiError):
    pass


class IvantiRetryable(IvantiError):
    """Timeout / connection error / 429 / 5xx that was not (or no longer) retried."""


class IvantiAuthError(IvantiError):
    pass


def odata_str(value: object) -> str:
    """OData string literal; single quotes doubled (confirmed accepted)."""
    return "'" + str(value).replace("'", "''") + "'"


def is_record_not_found(r: httpx.Response) -> bool:
    """404, or Ivanti's HTTP 400 ISM_4000 with one of the two confirmed not-found messages.
    Other ISM_4000 errors (bad field values, $top > 100) are real errors."""
    if r.status_code == 404:
        return True
    if r.status_code != 400:
        return False
    try:
        body = r.json()
    except ValueError:
        return False
    if not isinstance(body, dict) or body.get("code") != "ISM_4000":
        return False
    msgs = body.get("message") or []
    msgs = [msgs] if isinstance(msgs, str) else msgs
    return any("cannot be found in the business object" in str(m) or str(m).strip() == "Invalid key"
               for m in msgs)


def error_text(r: httpx.Response, limit: int = 500) -> str:
    return f"HTTP {r.status_code}: {r.text[:limit].strip()}"


def metadata_properties(xml: str, collection: str) -> list[str]:
    entity = collection.rstrip("s")
    block = re.search(rf'<EntityType Name="{re.escape(entity)}"[^>]*>(.*?)</EntityType>', xml, re.S)
    return re.findall(r'<Property Name="([^"]+)"', block.group(1)) if block else []
