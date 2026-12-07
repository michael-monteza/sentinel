"""Metadata-driven Service Request (or any Ivanti record) form filler.

Algorithm (``.claude/rules/ivanti-selectors.md``):
1. load ``config/sr_overrides.json`` (default -> offering -> runtime/profile overrides);
2. scan visible fields; apply overrides first, then generate values for the remaining
   mandatory fields by type (text/textarea/number, combo/picklist, date, checkbox/radio);
3. after every combo/checkbox/radio change wait 500 ms and re-scan for cascades;
4. compare the final field set (+ optional ServiceReqTemplateParams names) with
   ``artifacts/schema_snapshots/{host_slug}_{offering_slug}.json``; emit SCHEMA_DRIFT on change
   and refresh the snapshot.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Awaitable, Callable, Iterable, Mapping, Optional

from pydantic import BaseModel, Field

from app.core.ivanti_config import host_slug, slugify
from app.runners.form_driver import FieldInfo, FormDriver
from app.runners.runner_models import PROJECT_ROOT, utc_now

log = logging.getLogger(__name__)

DEFAULT_OVERRIDES = PROJECT_ROOT / "config" / "sr_overrides.json"
DEFAULT_TEXT = "[AUTO-TEST] Automated UAT Input"
CASCADE_WAIT_MS = 500


def norm_label(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (label or "").lower()).strip()


class OverrideSet(BaseModel):
    fields: dict[str, str] = Field(default_factory=dict)       # normalized label -> value
    generators: dict[str, str] = Field(default_factory=dict)
    skip: set[str] = Field(default_factory=set)

    def value_for(self, label: str) -> Optional[str]:
        return self.fields.get(norm_label(label))


def load_overrides(offering: str, path: Optional[Path] = None,
                   runtime: Optional[Mapping[str, str]] = None) -> OverrideSet:
    """Merge default < offering (case-insensitive title) < runtime/profile overrides."""
    path = path or DEFAULT_OVERRIDES
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    merged: dict[str, str] = {}
    for label, value in (cfg.get("default", {}).get("fields") or {}).items():
        merged[norm_label(label)] = str(value)
    for title, block in (cfg.get("offerings") or {}).items():
        if title.strip().lower() == (offering or "").strip().lower():
            for label, value in (block.get("fields") or {}).items():
                merged[norm_label(label)] = str(value)
    for label, value in (runtime or {}).items():
        merged[norm_label(label)] = str(value)
    return OverrideSet(fields=merged, generators=cfg.get("generators") or {},
                       skip={norm_label(s) for s in cfg.get("skip_fields") or []})


def date_value(spec: str = "tomorrow", placeholder: str = "", today: Optional[date] = None) -> str:
    today = today or date.today()
    spec = (spec or "tomorrow").strip().lower()
    day = today if spec == "today" else today + timedelta(
        days=int(spec) if re.fullmatch(r"[+-]?\d+", spec) else 1)
    ph = placeholder.lower()
    if "mm/dd/yyyy" in ph:
        return day.strftime("%m/%d/%Y")
    if "dd/mm/yyyy" in ph:
        return day.strftime("%d/%m/%Y")
    return day.isoformat()


def generated_value(field: FieldInfo, generators: Mapping[str, str]) -> Optional[str]:
    """Value for a mandatory field with no override. None = let the driver pick (combo/check)."""
    if field.type in ("text", "textarea"):
        return generators.get(field.type, DEFAULT_TEXT).replace("{label}", field.label)
    if field.type == "number":
        return generators.get("number", "1")
    if field.type == "date":
        return date_value(generators.get("date", "tomorrow"), field.placeholder)
    return None


class FilledField(BaseModel):
    label: str
    type: str
    value: str
    source: str           # override | generated


class SchemaDrift(BaseModel):
    snapshot_path: str
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    changed: list[str] = Field(default_factory=list)
    api_added: list[str] = Field(default_factory=list)
    api_removed: list[str] = Field(default_factory=list)

    @property
    def has_drift(self) -> bool:
        return any((self.added, self.removed, self.changed, self.api_added, self.api_removed))

    def summary(self) -> str:
        parts = [f"{k}: {', '.join(v)}" for k, v in self.model_dump().items()
                 if isinstance(v, list) and v]
        return "; ".join(parts)


class FillReport(BaseModel):
    filled: list[FilledField] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    passes: int = 0
    final_fields: list[FieldInfo] = Field(default_factory=list)
    drift: Optional[SchemaDrift] = None
    baseline_created: bool = False


def _identities(fields: Iterable[FieldInfo]) -> list[tuple[str, FieldInfo]]:
    """Stable identity label|type#n (ExtJS may re-render elements during cascades)."""
    seen: Counter = Counter()
    out = []
    for f in fields:
        base = f"{norm_label(f.label)}|{f.type}"
        seen[base] += 1
        out.append((f"{base}#{seen[base]}", f))
    return out


DriftCallback = Callable[[SchemaDrift], Awaitable[None]]


class DynamicFormFiller:
    def __init__(self, driver: FormDriver, offering: str, base_url: str, *,
                 overrides: Optional[OverrideSet] = None, snapshots_dir: Optional[Path] = None,
                 on_drift: Optional[DriftCallback] = None, cascade_wait_ms: int = CASCADE_WAIT_MS,
                 max_passes: int = 10):
        self.driver = driver
        self.offering = offering
        self.base_url = base_url
        self.overrides = overrides or load_overrides(offering)
        self.snapshots_dir = snapshots_dir or PROJECT_ROOT / "artifacts" / "schema_snapshots"
        self.on_drift = on_drift
        self.cascade_wait_ms = cascade_wait_ms
        self.max_passes = max_passes

    @property
    def snapshot_path(self) -> Path:
        return self.snapshots_dir / f"{host_slug(self.base_url)}_{slugify(self.offering)}.json"

    async def fill(self, api_params: Optional[list[str]] = None) -> FillReport:
        report = FillReport()
        handled: set[str] = set()
        while report.passes < self.max_passes:
            report.passes += 1
            pending = [(i, f) for i, f in _identities(await self.driver.scan()) if i not in handled]
            if not pending:
                break
            cascaded = False
            for ident, f in pending:
                handled.add(ident)
                if norm_label(f.label) in self.overrides.skip:
                    continue
                if await self._apply(f, report) and f.is_choice:
                    await self.driver.wait(self.cascade_wait_ms)   # let dependent fields appear
                    cascaded = True
                    break
            if not cascaded:
                break
        report.final_fields = await self.driver.scan()
        report.drift, report.baseline_created = self.compare_snapshot(report.final_fields, api_params)
        if report.drift is not None and report.drift.has_drift and self.on_drift is not None:
            await self.on_drift(report.drift)
        return report

    async def _apply(self, f: FieldInfo, report: FillReport) -> bool:
        override = self.overrides.value_for(f.label)
        if override is None and not f.required:
            return False
        if override is None and f.value.strip() and f.value != "false":
            return False   # mandatory but already populated (e.g. Customer defaults to requester)
        value = override if override is not None else generated_value(f, self.overrides.generators)
        try:
            if f.type == "combo":
                value = await self.driver.choose(f, value)
            elif f.type == "lookup":
                value = await self.driver.lookup(f, value)
            elif f.type in ("checkbox", "radio"):
                value = await self.driver.check(f, value)
            else:
                await self.driver.fill(f, value or "")
        except Exception as e:
            report.errors.append(f"{f.label}: {type(e).__name__}: {e}")
            log.warning("could not fill %r: %s", f.label, e)
            return False
        report.filled.append(FilledField(label=f.label, type=f.type, value=value or "",
                                         source="override" if override is not None else "generated"))
        return True

    # ------------------------------------------------------------------ schema drift
    def compare_snapshot(self, fields: list[FieldInfo], api_params: Optional[list[str]] = None,
                         ) -> tuple[Optional[SchemaDrift], bool]:
        """Compare with the stored snapshot, then refresh it. Returns (drift|None, baseline_created)."""
        current = {ident: {"label": f.label, "type": f.type, "required": f.required}   # unlabeled
                   for ident, f in _identities(fields) if norm_label(f.label)}           # vary per load
        path = self.snapshot_path
        previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        keep_api = api_params if api_params is not None else (previous or {}).get("api_params")
        self._write_snapshot(current, keep_api)
        if previous is None:
            return None, True
        old = {k: v for k, v in previous.get("fields", {}).items() if norm_label(v.get("label", ""))}
        drift = SchemaDrift(snapshot_path=str(path))
        drift.added = sorted(current[k]["label"] for k in current.keys() - old.keys())
        drift.removed = sorted(old[k]["label"] for k in old.keys() - current.keys())
        drift.changed = sorted(current[k]["label"] for k in current.keys() & old.keys()
                               if current[k]["required"] != old[k].get("required"))
        if api_params is not None and previous.get("api_params") is not None:
            before, now = set(previous["api_params"]), set(api_params)
            drift.api_added, drift.api_removed = sorted(now - before), sorted(before - now)
        return drift, False

    def _write_snapshot(self, fields: dict, api_params: Optional[list[str]]) -> None:
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        data = {"offering": self.offering, "host": host_slug(self.base_url),
                "captured_at": utc_now().isoformat(), "fields": fields,
                "api_params": sorted(api_params) if api_params is not None else None}
        self.snapshot_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
