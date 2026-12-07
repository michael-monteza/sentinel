"""Registry of reusable Ivanti workflow actions (UI and/or API primitives)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

from app.runners.runner_models import StepOutcome

if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Page

    from app.core.ivanti_api import IvantiClient
    from app.runners.base_runner import BaseRunner
    from app.runners.scenario_dispatcher import PlannedStep


@dataclass
class ActionContext:
    runner: "BaseRunner"
    step: "PlannedStep"
    api: Optional["IvantiClient"] = None
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def page(self) -> "Page":
        if self.runner.page is None:
            raise RuntimeError("browser page not started")
        return self.runner.page

    @property
    def state(self) -> dict[str, Any]:
        return self.runner.state

    @property
    def run_id(self) -> str:
        return self.runner.session.run_id

    @property
    def profile(self) -> dict[str, Any]:
        return self.runner.session.profile

    def marker_subject(self, kind: str) -> str:
        """Unique, cleanup-scoped title for records this run creates."""
        return f"{run_marker(self.run_id)} {kind}"


def run_marker(run_id: str) -> str:
    """Prefix shared by every record one run creates (scopes auto-cleanup to that run)."""
    return f"[AUTO-TEST] Sentinel {run_id}"


Handler = Callable[[ActionContext], Awaitable[Optional[StepOutcome]]]


@dataclass(frozen=True)
class ActionSpec:
    name: str
    handler: Handler
    needs_session: bool = True     # requires a logged-in browser session
    desktop_only: bool = False     # Windows desktop console (EPM) - not automatable on Linux
    description: str = ""


ACTIONS: dict[str, ActionSpec] = {}


def action(name: str, *, needs_session: bool = True, desktop_only: bool = False,
           description: str = "") -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        if name in ACTIONS and ACTIONS[name].handler is not fn:
            raise ValueError(f"action {name!r} registered twice")
        ACTIONS[name] = ActionSpec(name, fn, needs_session, desktop_only, description or (fn.__doc__ or ""))
        return fn
    return register


def get_action(name: str) -> ActionSpec:
    try:
        return ACTIONS[name]
    except KeyError:
        raise KeyError(f"unknown action {name!r}; known: {', '.join(sorted(ACTIONS))}") from None
