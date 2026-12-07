"""Client profiles: JSON files in config/profiles/ plus profiles saved through the API (SQLite).

A saved profile with the same id overrides the file. Secrets are stripped before storage.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

from app.core.database import Database

log = logging.getLogger(__name__)
PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
SECRET_KEYS = re.compile(r"pass(word)?|api_?key|secret|token|credential", re.I)


def strip_secrets(data: Any, path: str = "") -> tuple[Any, list[str]]:
    """Remove secret-looking keys anywhere in the profile; returns (clean, removed paths)."""
    removed: list[str] = []
    if isinstance(data, dict):
        clean = {}
        for k, v in data.items():
            key_path = f"{path}.{k}" if path else str(k)
            if SECRET_KEYS.search(str(k)) and not str(k).endswith("_env"):
                removed.append(key_path)   # *_env keys only name an env var: allowed
                continue
            clean[k], sub = strip_secrets(v, key_path)
            removed.extend(sub)
        return clean, removed
    if isinstance(data, list):
        out = []
        for i, v in enumerate(data):
            item, sub = strip_secrets(v, f"{path}[{i}]")
            out.append(item)
            removed.extend(sub)
        return out, removed
    return data, removed


def file_profiles(directory: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in sorted(Path(directory).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("skipping unreadable profile %s: %s", path.name, e)
            continue
        if isinstance(data, dict):
            data.setdefault("profile_id", path.stem)
            out[str(data["profile_id"])] = {**data, "source": "file"}
    return out


class ProfileStore:
    def __init__(self, db: Database, directory: Path):
        self.db = db
        self.directory = Path(directory)

    async def list(self) -> list[dict]:
        merged = file_profiles(self.directory)
        for data in await self.db.list_profiles():
            merged[data["profile_id"]] = {**data, "source": "saved"}
        return [merged[k] for k in sorted(merged)]

    async def get(self, profile_id: Optional[str]) -> Optional[dict]:
        if not profile_id:
            return None
        saved = await self.db.get_profile(profile_id)
        if saved is not None:
            return {**saved, "source": "saved"}
        return file_profiles(self.directory).get(profile_id)

    async def save(self, data: dict) -> tuple[dict, list[str]]:
        profile_id = str(data.get("profile_id") or "").strip()
        if not PROFILE_ID_RE.match(profile_id):
            raise ValueError("profile_id must be 1-64 chars: letters, digits, '_', '.', '-'")
        clean, removed = strip_secrets({k: v for k, v in data.items() if k != "source"})
        clean["profile_id"] = profile_id
        if removed:
            log.warning("profile %s: dropped secret fields %s", profile_id, removed)
        await self.db.save_profile(profile_id, clean)
        return {**clean, "source": "saved"}, removed
