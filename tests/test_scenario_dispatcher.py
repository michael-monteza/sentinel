"""Scenario dispatcher: UAT row -> action mapping, JSON scenarios, EPM skip on Linux."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.excel_handler import parse_workbook
from app.core.excel_models import StepResult
from app.runners.action_registry import ACTIONS
from app.runners.intent_rules import detect_module
from app.runners.roles import quoted_role, resolve_role
from app.runners.runner_models import StepOutcome
from app.runners.scenario_dispatcher import ScenarioDispatcher, ScenarioFile, load_scenarios
from tests._helpers import PROFILE


@pytest.fixture
def baseline(baseline_path):
    return parse_workbook(baseline_path)


def actions_for(plan) -> list[str]:
    return [p.action for p in plan]


def test_every_nsc_row_maps_to_a_registered_action(baseline):
    d = ScenarioDispatcher(profile=PROFILE)
    plans = {s.name: d.plan_sheet(s) for s in baseline.sheets}
    assert sum(len(p) for p in plans.values()) == baseline.total_steps == 58
    assert all(p.action in ACTIONS for plan in plans.values() for p in plan)
    assert actions_for(plans["Incident (NSCServiceDesk)"]) == [
        "common.login", "common.open_workspace", "incident.create", "ticket.view", "ticket.assign",
        "ticket.set_status", "ticket.set_status", "ticket.set_status", "ticket.create_task",
        "ticket.link_ci"]
    assert [p.params.get("status") for p in plans["Incident (NSCServiceDesk)"][5:8]] == \
        ["hold", "Resolved", "Closed"]
    assert actions_for(plans["Service Request (Self-Service)"]) == [
        "common.login", "sr.create", "ticket.view", "ticket.add_note", "ticket.add_attachment"]
    assert actions_for(plans["IT Asset Management"])[2:] == [
        "itam.create_ci", "itam.view_ci", "itam.update_ci", "itam.link_ci"]
    assert set(actions_for(plans["IT Asset - Discovery"])) == {"epm.desktop"}
    assert sum(p.source == "fallback" for plan in plans.values() for p in plan) == 0


def test_roles_resolved_from_profile_sheet_title_and_step_text(baseline):
    d = ScenarioDispatcher(profile=PROFILE)
    role = lambda name: d.plan_sheet(baseline.get(name))[0].role  # noqa: E731
    assert role("Incident (Self-Service)") == "Self Service"
    assert role("Incident (ServiceDesk)") == "Service Desk Analyst"
    assert role(" Service Request (ResolverTechn") == "Resolver (institution)"
    no_profile = ScenarioDispatcher().plan_sheet(baseline.get(" Service Request (ResolverTechn"))
    assert no_profile[0].role == "Resolver (institution)"      # quoted in the step text
    assert no_profile[0].role_key == "resolver"


def test_role_and_module_helpers():
    assert quoted_role('After logging in, select the “Service Desk Analyst” role') == \
        "Service Desk Analyst"
    assert resolve_role("Incident (Self-Service)") == "Self Service"
    assert resolve_role("Ops", profile_roles={"resolver": "Tier 2 Resolver"}, sheet_role_key="resolver") \
        == "Tier 2 Resolver"
    assert detect_module("Configuration Item") == "itam"
    assert detect_module(None, "IT Asset - Discovery") == "epm"
    assert detect_module("", "Change Board") is None


def test_title_wins_over_scenario_text():
    d = ScenarioDispatcher()
    # Scenario text mentions "incident" but the title says Create Task.
    assert d.match("incident", "Create Task", "Creating task under the incident")[0] == "ticket.create_task"
    assert d.match("incident", "Something unusual", "", "") == ("manual.verify", {}, "fallback")


def write(dir_: Path, name: str, data: dict) -> None:
    (dir_ / name).write_text(json.dumps(data), encoding="utf-8")


def test_custom_json_rules_and_bound_steps(tmp_path, baseline):
    write(tmp_path, "nsc_overrides.json", {
        "name": "NSC tweaks",
        "rules": [{"match": r"add note", "action": "ticket.add_note", "params": {"text": "UAT note"}}],
    })
    write(tmp_path, "selfservice_incident.json", {
        "sheet": "Incident (Self-Service)",
        "steps": [{"step_no": 2, "title": "Report via catalog", "action": "incident.create",
                   "params": {"offering": "Report an Issue"}}],
    })
    scenarios = load_scenarios(tmp_path)
    assert {s.name for s in scenarios} == {"NSC tweaks", "selfservice_incident"}
    plan = ScenarioDispatcher(scenarios, PROFILE).plan_sheet(baseline.get("Incident (Self-Service)"))
    assert (plan[1].source, plan[1].title, plan[1].params) == \
        ("scenario", "Report via catalog", {"offering": "Report an Issue"})
    assert (plan[3].source, plan[3].params) == ("custom", {"text": "UAT note"})
    assert plan[1].role == "Self Service"


@pytest.mark.parametrize("bad,error", [
    ({"rules": [{"match": "x", "action": "no.such"}]}, "unknown action"),
    ({"rules": [{"match": "(", "action": "ticket.view"}]}, "invalid scenario"),
    ({"steps": [{"title": "t"}]}, "invalid scenario"),
])
def test_invalid_scenario_files_are_rejected(tmp_path, bad, error):
    write(tmp_path, "bad.json", bad)
    with pytest.raises(ValueError, match=error):
        load_scenarios(tmp_path)


def test_project_scenarios_dir_loads():
    assert isinstance(load_scenarios(), list)


def test_standalone_scenario_plan():
    scen = ScenarioFile(name="CI smoke", role="Service Desk Analyst", module="itam", steps=[
        {"title": "Login", "action": "common.login"},
        {"title": "New laptop CI", "action": "itam.create_ci", "params": {"ci_type": "Computer"}}])
    plan = ScenarioDispatcher().plan_scenario(scen)
    assert [(p.step_no, p.action, p.role_key, p.module) for p in plan] == [
        (1, "common.login", "service_desk", "itam"), (2, "itam.create_ci", "service_desk", "itam")]


class FakeRunner:
    """Records calls; executes handlers in-process without a browser."""

    def __init__(self):
        self.events: list[dict] = []
        self.calls: list[tuple] = []

    async def info(self, message, meta=None):
        self.events.append({"status": "INFO", "message": message, "sheet": meta.sheet})

    async def skip_step(self, meta, message):
        self.calls.append(("skip", meta.step_no))
        return StepResult(sheet=meta.sheet, step_no=meta.step_no, status="INFO", message=message)

    async def run_step(self, meta, action, role=None, needs_session=True):
        self.calls.append(("run", meta.step_no, role, needs_session))
        outcome = await action()
        return StepResult(sheet=meta.sheet, step_no=meta.step_no, status=outcome.status,
                          message=outcome.message)


@pytest.mark.parametrize("platform,expected_call", [("linux", "skip"), ("win32", "run")])
async def test_epm_desktop_steps_skip_on_linux_with_info(baseline, platform, expected_call):
    d = ScenarioDispatcher(profile=PROFILE, host_platform=platform)
    plan = d.plan_sheet(baseline.get("IT Asset - Discovery"))
    runner = FakeRunner()
    results = await d.execute(plan, runner)
    assert len(results) == 7 and {r.status for r in results} == {"INFO"}
    assert {c[0] for c in runner.calls} == {expected_call}
    if platform == "linux":
        assert len(runner.events) == 7 and "Linux" in runner.events[0]["message"]
        assert all("Windows EPM desktop console" in r.message for r in results)
    else:
        assert runner.calls[0][3] is False                         # no browser session needed
        assert "manual evidence" in results[0].message


async def test_execute_passes_role_and_params_to_handlers(baseline, monkeypatch):
    seen = []

    async def fake_assign(ctx):
        seen.append((ctx.step.title, ctx.params, ctx.step.module))
        return StepOutcome.passed("ok")
    monkeypatch.setitem(ACTIONS, "ticket.assign", ACTIONS["ticket.assign"].__class__(
        "ticket.assign", fake_assign))
    d = ScenarioDispatcher(profile=PROFILE)
    plan = [p for p in d.plan_sheet(baseline.get("Incident (ServiceDesk)")) if p.action == "ticket.assign"]
    plan[0].params["team"] = "Service Desk"
    runner = FakeRunner()
    results = await d.execute(plan, runner)
    assert results[0].status == "PASSED"
    assert runner.calls == [("run", 5, "Service Desk Analyst", True)]
    assert seen[0][1] == {"team": "Service Desk"} and seen[0][2] == "incident"


async def test_unmatched_rows_fall_back_to_manual_info():
    d = ScenarioDispatcher()
    from app.core.excel_models import TestSheet, TestStep
    sheet = TestSheet(name="Change Mgmt", index=0, header_row=1, columns={"status": 3}, headers={},
                      steps=[TestStep(row=2, step_no=1, process_step="Approve change at CAB")])
    plan = d.plan_sheet(sheet)
    assert plan[0].action == "manual.verify"
    results = await d.execute(plan, FakeRunner())
    assert results[0].status == "INFO" and "manual verification" in results[0].message
