"""Built-in mapping from UAT row text (Business Process Steps / Scenario) to actions.

Rules are ordered; the first match wins. Custom rules from ``config/scenarios/*.json``
are evaluated before these.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

MODULE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("epm", re.compile(r"\bEPM\b|discovery|endpoint manager", re.I)),
    ("service_request", re.compile(r"service\s*req", re.I)),
    ("incident", re.compile(r"incident", re.I)),
    ("itam", re.compile(r"asset|configuration\s*item|\bCIs?\b|\bITAM\b", re.I)),
)
WORKSPACES: dict[str, tuple[str, ...]] = {
    "incident": ("Incident",),
    "service_request": ("Service Request", "Service Requests"),
    "itam": ("Configuration Item", "Configuration Items", "CI"),
}


def detect_module(*texts: Optional[str]) -> Optional[str]:
    """Module of a step from (in priority order) the row's Module cell, sheet title, step text."""
    for text in texts:
        if not text:
            continue
        for key, pattern in MODULE_PATTERNS:
            if pattern.search(text):
                return key
    return None


@dataclass(frozen=True)
class IntentRule:
    pattern: re.Pattern[str]
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    modules: Optional[frozenset[str]] = None    # None = any module

    def matches(self, text: str, module: Optional[str]) -> bool:
        if self.modules is not None and module not in self.modules:
            return False
        return bool(self.pattern.search(text))


def rule(regex: str, action: str, modules: Optional[set[str]] = None, **params: Any) -> IntentRule:
    return IntentRule(re.compile(regex, re.I), action, params,
                      frozenset(modules) if modules is not None else None)


TICKETS = {"incident", "service_request"}

BUILTIN_RULES: tuple[IntentRule, ...] = (
    rule(r".", "epm.desktop", {"epm"}),
    rule(r"\blog\s*-?\s*in\b|\blogin\b|access to the ivanti", "common.login"),
    rule(r"access\w*\b.*\bworkspace\b", "common.open_workspace"),
    # ITAM / CI
    rule(r"(creat\w*|new)\b.*\bCI\b|creat\w* a new ci", "itam.create_ci", {"itam"}),
    rule(r"updat\w*.*\b(CI|status)\b|lifecycle", "itam.update_ci", {"itam"}),
    rule(r"link\w*\b.*\b(CI|asset)\b.*(incident|service request|ticket)", "itam.link_ci", {"itam"}),
    rule(r"view\w*|filter\w*", "itam.view_ci", {"itam"}),
    # tickets
    rule(r"creat\w*\b.*\bincident|report new incident|incident using", "incident.create", {"incident"}),
    rule(r"service request creation|creat\w*\b.*service request", "sr.create", {"service_request"}),
    rule(r"assign\w*\b.*\b(team|owner)|team and an owner", "ticket.assign", TICKETS),
    rule(r"on\s*-?\s*hold", "ticket.set_status", TICKETS, status="hold"),
    rule(r"\bresolv\w*", "ticket.set_status", TICKETS, status="Resolved"),
    rule(r"\bfulfil\w*", "ticket.set_status", TICKETS, status="Fulfilled"),
    rule(r"\bclos\w*", "ticket.set_status", TICKETS, status="Closed"),
    rule(r"\b(create|new)\s+task\b|\btask\b", "ticket.create_task", TICKETS),
    rule(r"\blink\w*\b.*\b(asset|CI)s?\b", "ticket.link_ci", TICKETS),
    rule(r"\badd\w*\s+note|\bnotes?\b", "ticket.add_note", TICKETS),
    rule(r"attachment", "ticket.add_attachment", TICKETS),
    rule(r"\bview\w*\b", "ticket.view", TICKETS),
)
FALLBACK_ACTION = "manual.verify"


def match_rules(rules: tuple[IntentRule, ...] | list[IntentRule], text: str,
                module: Optional[str]) -> Optional[IntentRule]:
    return next((r for r in rules if r.matches(text, module)), None)
