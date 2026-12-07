"""Role detection from sheet titles / step text / client profile.

Logical roles are stable keys; the tenant-specific label (what the role tile shows)
comes from the profile ``roles`` map, falling back to Ivanti's stock names.
"""
from __future__ import annotations

import re
from typing import Mapping, Optional

STOCK_LABELS = {
    "self_service": "Self Service",
    "service_desk": "Service Desk Analyst",
    "resolver": "Resolver",
    "admin": "Administrator",
}
# Ordered: more specific patterns first.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("self_service", re.compile(r"self[\s_-]*service", re.I)),
    ("service_desk", re.compile(r"service[\s_-]*desk|servicedesk", re.I)),
    ("resolver", re.compile(r"resolver", re.I)),
    ("admin", re.compile(r"\badmin(istrator)?\b", re.I)),
)
_QUOTED_ROLE = re.compile(r"select(?:\s+the)?\s+[\"'“‘]([^\"'”’]+)[\"'”’]\s+role", re.I)


def detect_role_key(*texts: Optional[str]) -> Optional[str]:
    """First logical role mentioned in the given texts (sheet title first, then step text)."""
    for text in texts:
        if not text:
            continue
        for key, pattern in _PATTERNS:
            if pattern.search(text):
                return key
    return None


def quoted_role(text: Optional[str]) -> Optional[str]:
    """'After logging in, select the "Resolver (institution)" role' -> 'Resolver (institution)'."""
    m = _QUOTED_ROLE.search(text or "")
    return m.group(1).strip() if m else None


def resolve_role(sheet_name: str, step_text: str = "", profile_roles: Optional[Mapping[str, str]] = None,
                 sheet_role_key: Optional[str] = None) -> Optional[str]:
    """Tenant role label to select for a step.

    Priority: explicit profile sheet mapping > role quoted in the step text >
    keyword detection on sheet title / step text."""
    roles = {**STOCK_LABELS, **(profile_roles or {})}
    if sheet_role_key and sheet_role_key in roles:
        return roles[sheet_role_key]
    quoted = quoted_role(step_text)
    if quoted:
        return quoted
    key = detect_role_key(sheet_name, step_text)
    return roles.get(key) if key else None
