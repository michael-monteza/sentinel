"""Run request / job models shared by the API, orchestrator, executor and polling agent.

Credentials are held in memory only: they are never written to SQLite, logs or reports.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, SecretStr, field_validator

from app.core.ivanti_config import normalize_base_url

RunStatus = Literal["PENDING", "RUNNING", "COMPLETED", "FAILED", "ABORTED"]
ACTIVE_STATUSES = ("PENDING", "RUNNING")
TERMINAL_STATUSES = ("COMPLETED", "FAILED", "ABORTED")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


def valid_run_id(run_id: str) -> bool:
    return bool(RUN_ID_RE.match(run_id or ""))


def target_key(url: str) -> str:
    """Lock key: one active run per normalized target URL (case-insensitive)."""
    return normalize_base_url(url).lower().rstrip("/")


class RunCredentials(BaseModel):
    """Runtime session credentials typed into the dashboard (memory only)."""

    username: str = ""
    password: SecretStr = SecretStr("")
    role: str = ""
    tenant: str = ""
    api_key: SecretStr = SecretStr("")
    auth_mode: Optional[Literal["api_key", "session", "none"]] = None

    @property
    def has_ui_login(self) -> bool:
        return bool(self.username and self.password.get_secret_value())

    def api_mode(self) -> str:
        """api_key when a key is given; session REST auth only when explicitly requested."""
        if self.auth_mode:
            return self.auth_mode
        return "api_key" if self.api_key.get_secret_value() else "none"

    def ivanti_payload(self, base_url: str, verify_tls: bool = True) -> dict[str, Any]:
        return {"base_url": base_url, "auth_mode": self.api_mode(), "username": self.username,
                "password": self.password.get_secret_value(), "tenant": self.tenant,
                "role": self.role, "api_key": self.api_key.get_secret_value(),
                "verify_tls": verify_tls}

    def reveal(self) -> dict[str, Any]:
        """Plain dict for the agent hand-off (sent only over the authenticated agent channel)."""
        data = self.model_dump(exclude={"password", "api_key"})
        data["password"] = self.password.get_secret_value()
        data["api_key"] = self.api_key.get_secret_value()
        return data


class RunRequest(BaseModel):
    target_url: Optional[str] = None
    template_id: Optional[str] = None
    profile_id: Optional[str] = None
    sheets: list[str] = Field(default_factory=list, description="empty = every executable sheet")
    scenarios: list[str] = Field(default_factory=list, description="standalone JSON scenario names")
    credentials: RunCredentials = Field(default_factory=RunCredentials)
    auto_cleanup: Optional[bool] = None
    headless: bool = True

    @field_validator("target_url")
    @classmethod
    def _url(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v.strip() and not re.match(r"^(https?://)?[\w.-]+", v.strip()):
            raise ValueError("target_url is not a valid URL")
        return v.strip() if v else None

    def public_dict(self) -> dict[str, Any]:
        """What may be persisted: no password / API key."""
        data = self.model_dump(exclude={"credentials"})
        data["credentials"] = {"username": self.credentials.username, "role": self.credentials.role,
                               "tenant": self.credentials.tenant,
                               "api_key_supplied": bool(self.credentials.api_key.get_secret_value())}
        return data


@dataclass
class RunJob:
    """A resolved, executable run (local process or remote agent)."""

    run_id: str
    target_url: str
    template_path: Path
    sheets: list[str] = field(default_factory=list)
    scenarios: list[str] = field(default_factory=list)
    profile: dict[str, Any] = field(default_factory=dict)
    credentials: RunCredentials = field(default_factory=RunCredentials)
    auto_cleanup: bool = False
    headless: bool = True
    step_timeout_s: float = 20.0
    screenshots_root: Path = Path("artifacts/screenshots")
    snapshots_dir: Path = Path("artifacts/schema_snapshots")
    scenarios_dir: Optional[Path] = None

    def __repr__(self) -> str:  # dataclass repr would expose nothing secret, but stay explicit
        return f"RunJob(run_id={self.run_id!r}, target_url={self.target_url!r}, sheets={self.sheets!r})"

    def agent_payload(self, template_url: str, include_credentials: bool) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "target_url": self.target_url, "template_url": template_url,
            "template_name": self.template_path.name, "sheets": self.sheets,
            "scenarios": self.scenarios, "profile": self.profile, "auto_cleanup": self.auto_cleanup,
            "headless": self.headless, "step_timeout_s": self.step_timeout_s,
            "credentials": self.credentials.reveal() if include_credentials else None,
        }


class AgentResult(BaseModel):
    """One step result as reported by a remote agent (screenshot as a server URL)."""

    sheet: str
    step_no: Any
    status: Literal["PASSED", "FAILED", "SCHEMA_DRIFT", "INFO", "SKIPPED"]
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    message: str = ""
    tested_by: Optional[str] = None
    screenshot_url: Optional[str] = None


class AgentComplete(BaseModel):
    run_id: str
    status: Literal["COMPLETED", "FAILED", "ABORTED"] = "COMPLETED"
    error: Optional[str] = None
    results: list[AgentResult] = Field(default_factory=list)
