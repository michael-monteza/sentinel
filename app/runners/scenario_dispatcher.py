"""Map UAT rows (or custom JSON scenarios) to reusable Ivanti actions and execute them.

Resolution order for a parsed Excel row:
1. a custom scenario bound to the sheet with an explicit step (``steps[].step_no``);
2. custom regex rules from ``config/scenarios/*.json`` (``rules``);
3. built-in rules (``intent_rules.BUILTIN_RULES``), matched on Business Process Steps,
   then Scenario, then the Steps text;
4. ``manual.verify`` (INFO, manual evidence).

Desktop-only actions (Windows EPM console) are skipped on Linux hosts with INFO.
"""
from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from app.core.excel_models import StepNo, StepResult, TestSheet
from app.core.excel_parser import step_key
from app.runners import common_actions, incident_runner, itam_runner, record_actions, sr_runner  # noqa: F401 (register)
from app.runners.action_registry import ACTIONS, ActionContext, get_action
from app.runners.intent_rules import BUILTIN_RULES, FALLBACK_ACTION, IntentRule, detect_module, match_rules
from app.runners.itam_runner import is_linux_host
from app.runners.roles import detect_role_key, resolve_role
from app.runners.runner_models import PROJECT_ROOT, StepMeta

log = logging.getLogger(__name__)
DEFAULT_SCENARIOS_DIR = PROJECT_ROOT / "config" / "scenarios"


# ---------------------------------------------------------------- JSON scenario schema
def _known_action(name: str) -> str:
    get_action(name)          # raises KeyError with the list of known actions
    return name


class CustomRule(BaseModel):
    match: str
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    modules: Optional[list[str]] = None

    @field_validator("action")
    @classmethod
    def _check_action(cls, v: str) -> str:
        return _known_action(v)

    @field_validator("match")
    @classmethod
    def _valid_regex(cls, v: str) -> str:
        re.compile(v)
        return v

    def to_rule(self) -> IntentRule:
        return IntentRule(re.compile(self.match, re.I), self.action, self.params,
                          frozenset(self.modules) if self.modules else None)


class ScenarioStep(BaseModel):
    title: str
    action: str
    step_no: Optional[StepNo] = None
    params: dict[str, Any] = Field(default_factory=dict)
    role: Optional[str] = None
    module: Optional[str] = None

    @field_validator("action")
    @classmethod
    def _check_action(cls, v: str) -> str:
        return _known_action(v)


class ScenarioFile(BaseModel):
    name: str
    sheet: Optional[str] = None            # bind to a workbook sheet (exact title)
    role: Optional[str] = None
    module: Optional[str] = None
    rules: list[CustomRule] = Field(default_factory=list)
    steps: list[ScenarioStep] = Field(default_factory=list)
    source_path: Optional[str] = None


def load_scenarios(directory: Optional[Path] = None) -> list[ScenarioFile]:
    directory = directory or DEFAULT_SCENARIOS_DIR
    out: list[ScenarioFile] = []
    for path in sorted(Path(directory).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("name", path.stem)
        data["source_path"] = str(path)
        try:
            out.append(ScenarioFile(**data))
        except Exception as e:
            raise ValueError(f"invalid scenario file {path.name}: {e}") from e
    return out


# ---------------------------------------------------------------- planning
@dataclass
class PlannedStep:
    sheet: str
    step_no: StepNo
    title: str
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    role: Optional[str] = None
    role_key: Optional[str] = None
    module: Optional[str] = None
    source: str = "builtin"                # scenario | custom | builtin | fallback

    @property
    def meta(self) -> StepMeta:
        return StepMeta(self.sheet, self.step_no, self.title)

    @property
    def desktop_only(self) -> bool:
        return ACTIONS[self.action].desktop_only


class ScenarioDispatcher:
    def __init__(self, scenarios: Optional[list[ScenarioFile]] = None,
                 profile: Optional[dict[str, Any]] = None, host_platform: str = sys.platform):
        self.scenarios = scenarios or []
        self.profile = profile or {}
        self.host_platform = host_platform
        self.custom_rules = [r.to_rule() for s in self.scenarios for r in s.rules]

    def _sheet_profile(self, sheet: str) -> dict[str, Any]:
        runners = self.profile.get("sheet_runners") or {}
        return runners.get(sheet) or next((v for k, v in runners.items() if k.strip() == sheet.strip()), {})

    def _bound_steps(self, sheet: str) -> dict[str, tuple[ScenarioFile, ScenarioStep]]:
        bound = {}
        for scen in self.scenarios:
            if scen.sheet is not None and scen.sheet.strip() == sheet.strip():
                for st in scen.steps:
                    if st.step_no is not None:
                        bound[step_key(st.step_no)] = (scen, st)
        return bound

    def plan_sheet(self, sheet: TestSheet) -> list[PlannedStep]:
        sheet_cfg = self._sheet_profile(sheet.name)
        bound = self._bound_steps(sheet.name)
        plan = []
        for row in sheet.steps:
            module = detect_module(row.module, sheet.name, row.process_step) or sheet_cfg.get("module")
            if sheet_cfg.get("runner") == "epm_discovery":
                module = "epm"
            role = resolve_role(sheet.name, row.steps, self.profile.get("roles"), sheet_cfg.get("role"))
            key = sheet_cfg.get("role") or detect_role_key(sheet.name, role)
            if step_key(row.step_no) in bound:
                scen, st = bound[step_key(row.step_no)]
                plan.append(PlannedStep(sheet.name, row.step_no, st.title or row.process_step, st.action,
                                        st.params, st.role or scen.role or role, key,
                                        st.module or scen.module or module, "scenario"))
                continue
            action, params, source = self.match(module, row.process_step, row.scenario, row.steps)
            plan.append(PlannedStep(sheet.name, row.step_no, row.process_step, action, params,
                                    role, key, module, source))
        return plan

    def match(self, module: Optional[str], *texts: str) -> tuple[str, dict[str, Any], str]:
        for text in texts:
            if not text:
                continue
            for rules, source in ((self.custom_rules, "custom"), (BUILTIN_RULES, "builtin")):
                hit = match_rules(rules, text, module)
                if hit is not None:
                    return hit.action, dict(hit.params), source
        return FALLBACK_ACTION, {}, "fallback"

    def plan_scenario(self, scenario: ScenarioFile) -> list[PlannedStep]:
        """Standalone JSON scenario (not bound to a workbook sheet)."""
        plan = []
        for i, st in enumerate(scenario.steps, start=1):
            role = st.role or scenario.role
            module = st.module or scenario.module or detect_module(st.title, scenario.name)
            plan.append(PlannedStep(scenario.sheet or scenario.name, st.step_no or i, st.title,
                                    st.action, st.params, role, detect_role_key(role), module, "scenario"))
        return plan

    # ---------------------------------------------------------------- execution
    async def execute(self, plan: list[PlannedStep], runner, api=None) -> list[StepResult]:
        results: list[StepResult] = []
        for step in plan:
            spec = get_action(step.action)
            if spec.desktop_only and is_linux_host(self.host_platform):
                msg = (f"Skipped on Linux host: '{step.title}' needs the Windows EPM desktop console "
                       "(run from a Windows agent or attach manual evidence)")
                log.info(msg)
                await runner.info(msg, step.meta)
                results.append(await runner.skip_step(step.meta, msg))
                continue
            ctx = ActionContext(runner=runner, step=step, api=api, params=dict(step.params))
            results.append(await runner.run_step(step.meta, lambda c=ctx, s=spec: s.handler(c),
                                                 role=step.role, needs_session=spec.needs_session))
        return results
