"""Shared models for the execution engine: run session, step outcome, telemetry events."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Optional, Union

from app.core.excel_models import StepNo

EventStatus = Literal["RUNNING", "PASSED", "FAILED", "SCHEMA_DRIFT", "INFO"]
EventCallback = Callable[[dict], Awaitable[None]]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCREENSHOTS = PROJECT_ROOT / "artifacts" / "screenshots"
DEFAULT_SNAPSHOTS = PROJECT_ROOT / "artifacts" / "schema_snapshots"
STEP_TIMEOUT_S = 20.0
VIEWPORT = {"width": 1920, "height": 1080}


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return f"Credentials(username={self.username!r}, password=***)"


@dataclass
class RunSession:
    """Everything a run needs, injected at runtime (never read from code)."""

    run_id: str
    base_url: str
    credentials: Credentials
    default_role: Optional[str] = None
    roles: dict[str, str] = field(default_factory=dict)  # logical key -> tenant role label
    headless: bool = True
    step_timeout_s: float = STEP_TIMEOUT_S
    screenshots_root: Path = DEFAULT_SCREENSHOTS
    snapshots_dir: Path = DEFAULT_SNAPSHOTS
    sr_overrides_path: Optional[Path] = None
    profile: dict[str, Any] = field(default_factory=dict)

    @property
    def screenshots_dir(self) -> Path:
        return self.screenshots_root / self.run_id


@dataclass
class StepMeta:
    sheet: str
    step_no: StepNo
    process_step: str


@dataclass
class StepOutcome:
    """What an action returns. Raising an exception means FAILED."""

    status: Literal["PASSED", "FAILED", "SCHEMA_DRIFT", "INFO"] = "PASSED"
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def info(cls, message: str, **data: Any) -> "StepOutcome":
        return cls("INFO", message, data)

    @classmethod
    def passed(cls, message: str = "", **data: Any) -> "StepOutcome":
        return cls("PASSED", message, data)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def make_event(run_id: str, meta: Optional[StepMeta], status: EventStatus, message: str = "",
               duration_ms: Optional[int] = None, screenshot_url: Optional[str] = None,
               **extra: Any) -> dict:
    """WebSocket payload as specified in ARCHITECTURE.md."""
    event: dict[str, Any] = {
        "run_id": run_id,
        "timestamp": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sheet": meta.sheet if meta else None,
        "step_no": meta.step_no if meta else None,
        "process_step": meta.process_step if meta else None,
        "status": status,
        "duration_ms": duration_ms,
        "message": message,
        "screenshot_url": screenshot_url,
    }
    event.update(extra)
    return event


def screenshot_url(path: Union[str, Path], root: Path = PROJECT_ROOT) -> str:
    """'/artifacts/screenshots/<run>/<file>.png' when under the project, else the file URI."""
    p = Path(path).resolve()
    try:
        return "/" + p.relative_to(root.resolve()).as_posix()
    except ValueError:
        return p.as_uri()
