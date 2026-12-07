"""Runtime settings for the server, orchestrator and polling agent (read from env / .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RunnerMode = Literal["local", "server", "agent"]
_MODES = ("local", "server", "agent")


def _bool(value: Optional[str], default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in ("false", "0", "no", "off")


def _path(value: Optional[str], default: Path) -> Path:
    if not value:
        return default
    p = Path(value)
    return p if p.is_absolute() else PROJECT_ROOT / p


def load_dotenv_file(path: Optional[Path] = None) -> None:
    """Load ``.env`` without overriding variables already set in the environment."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - python-dotenv is in requirements
        return
    load_dotenv(path or PROJECT_ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    runner_mode: RunnerMode = "local"
    artifacts_dir: Path = PROJECT_ROOT / "artifacts"
    sqlite_path: Path = PROJECT_ROOT / "artifacts" / "sentinel.db"
    profiles_dir: Path = PROJECT_ROOT / "config" / "profiles"
    scenarios_dir: Path = PROJECT_ROOT / "config" / "scenarios"
    web_dir: Path = PROJECT_ROOT / "app" / "web"
    agent_token: str = field(default="", repr=False)
    agent_server_url: str = ""
    agent_poll_interval_s: float = 5.0
    agent_allow_insecure: bool = False
    headless: bool = True
    step_timeout_s: float = 20.0
    max_upload_mb: int = 25

    def __post_init__(self) -> None:
        if self.runner_mode not in _MODES:
            raise ValueError(f"RUNNER_MODE must be one of {_MODES}, got {self.runner_mode!r}")

    @property
    def screenshots_dir(self) -> Path:
        return self.artifacts_dir / "screenshots"

    @property
    def reports_dir(self) -> Path:
        return self.artifacts_dir / "reports"

    @property
    def templates_dir(self) -> Path:
        return self.artifacts_dir / "templates"

    @property
    def uploads_dir(self) -> Path:
        return self.artifacts_dir / "uploads"

    @property
    def snapshots_dir(self) -> Path:
        return self.artifacts_dir / "schema_snapshots"

    @property
    def agent_routes_enabled(self) -> bool:
        return self.runner_mode == "server" and bool(self.agent_token)

    def ensure_dirs(self) -> None:
        for d in (self.artifacts_dir, self.screenshots_dir, self.reports_dir, self.uploads_dir,
                  self.snapshots_dir, self.sqlite_path.parent):
            d.mkdir(parents=True, exist_ok=True)

    def with_overrides(self, **kw) -> "Settings":
        return replace(self, **kw)

    @classmethod
    def from_env(cls, load_env_file: bool = True) -> "Settings":
        if load_env_file:
            load_dotenv_file()
        env = os.environ.get
        artifacts = _path(env("ARTIFACTS_DIR"), PROJECT_ROOT / "artifacts")
        return cls(
            runner_mode=(env("RUNNER_MODE") or "local").strip().lower(),  # type: ignore[arg-type]
            artifacts_dir=artifacts,
            sqlite_path=_path(env("SQLITE_PATH"), artifacts / "sentinel.db"),
            profiles_dir=_path(env("SENTINEL_PROFILES_DIR"), PROJECT_ROOT / "config" / "profiles"),
            scenarios_dir=_path(env("SENTINEL_SCENARIOS_DIR"), PROJECT_ROOT / "config" / "scenarios"),
            agent_token=env("AGENT_TOKEN") or "",
            agent_server_url=(env("AGENT_SERVER_URL") or "").rstrip("/"),
            agent_poll_interval_s=float(env("AGENT_POLL_INTERVAL_SECONDS") or 5),
            agent_allow_insecure=_bool(env("AGENT_ALLOW_INSECURE"), False),
            headless=_bool(env("PLAYWRIGHT_HEADLESS"), True),
            step_timeout_s=float(env("STEP_TIMEOUT_SECONDS") or 20),
            max_upload_mb=int(env("MAX_UPLOAD_MB") or 25),
        )
