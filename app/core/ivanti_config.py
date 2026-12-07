"""Runtime Ivanti connection settings: base-URL normalisation and auth mode.

Nothing here is hardcoded to a customer: the base URL, auth mode and credentials
arrive per run (dashboard payload, client profile or ``.env``).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Literal, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

AuthMode = Literal["api_key", "session", "none"]
_PAGE_SUFFIX = re.compile(r"/[^/]+\.aspx$", re.I)


def normalize_base_url(url: str) -> str:
    """'http://host/HEAT/Default.aspx#123?x' -> 'http://host/HEAT'; 'https://t.cloud/' -> 'https://t.cloud'.

    Works for on-prem (``/HEAT``) and cloud (root tenant URL) alike."""
    url = (url or "").strip()
    if not url:
        raise ValueError("base_url is required")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if not parts.netloc:
        raise ValueError(f"invalid base_url: {url!r}")
    path = _PAGE_SUFFIX.sub("", parts.path).rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc, path, "", ""))


def ui_entry_url(base_url: str) -> str:
    """Browser entry point for the HEAT web UI (login page redirects from here)."""
    return normalize_base_url(base_url) + "/"


def host_slug(url: str) -> str:
    """'http://nscitam.example.gov:8080/HEAT' -> 'nscitam_example_gov_8080'."""
    netloc = urlsplit(normalize_base_url(url)).netloc.lower()
    return re.sub(r"[^a-z0-9]+", "_", netloc).strip("_")


def slugify(text: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return slug[:max_len].rstrip("_") or "unnamed"


@dataclass(frozen=True)
class IvantiConfig:
    base_url: str
    auth_mode: AuthMode = "api_key"
    api_key: str = field(default="", repr=False)
    username: str = ""
    password: str = field(default="", repr=False)
    tenant: str = ""
    role: str = ""
    verify_tls: bool = True
    timeout: float = 30.0
    max_retries: int = 3
    backoff_base: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", normalize_base_url(self.base_url))
        if self.auth_mode not in ("api_key", "session", "none"):
            raise ValueError(f"unknown auth_mode: {self.auth_mode!r}")

    def __repr__(self) -> str:  # never leak secrets
        return (f"IvantiConfig(base_url={self.base_url!r}, auth_mode={self.auth_mode!r}, "
                f"username={self.username!r}, api_key=***, password=***, verify_tls={self.verify_tls})")

    @property
    def effective_tenant(self) -> str:
        """Session login tenant; defaults to the URL host (Ivanti's usual tenant id)."""
        return self.tenant or urlsplit(self.base_url).hostname or ""

    @property
    def has_credentials(self) -> bool:
        if self.auth_mode == "api_key":
            return bool(self.api_key)
        if self.auth_mode == "session":
            return bool(self.username and self.password)
        return False

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> "IvantiConfig":
        """Build from a runtime run payload / client profile (unknown keys ignored).

        ``auth_mode`` defaults to ``api_key`` when a key is present, ``session`` when
        username+password are present, else ``none`` (UI-only run)."""
        p = {k: v for k, v in payload.items() if v not in (None, "")}
        mode = p.get("auth_mode") or ("api_key" if p.get("api_key") else
                                       "session" if p.get("username") and p.get("password") else "none")
        return cls(
            base_url=str(p.get("base_url", "")), auth_mode=mode,  # type: ignore[arg-type]
            api_key=str(p.get("api_key", "")), username=str(p.get("username", "")),
            password=str(p.get("password", "")), tenant=str(p.get("tenant", "")),
            role=str(p.get("role", "")), verify_tls=_bool(p.get("verify_tls", True)),
            timeout=float(p.get("timeout", 30.0)),  # type: ignore[arg-type]
            max_retries=int(p.get("max_retries", 3)),  # type: ignore[arg-type]
        )

    @classmethod
    def from_env(cls, overrides: Optional[Mapping[str, object]] = None) -> "IvantiConfig":
        env = {
            "base_url": os.getenv("IVANTI_BASE_URL", ""), "auth_mode": os.getenv("IVANTI_AUTH_MODE", ""),
            "api_key": os.getenv("IVANTI_API_KEY", ""), "username": os.getenv("IVANTI_USERNAME", ""),
            "password": os.getenv("IVANTI_PASSWORD", ""), "tenant": os.getenv("IVANTI_TENANT", ""),
            "role": os.getenv("IVANTI_ROLE", ""), "verify_tls": os.getenv("IVANTI_VERIFY_TLS", "true"),
        }
        env.update(overrides or {})
        return cls.from_payload(env)


def _bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "0", "no", "off")
