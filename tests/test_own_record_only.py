"""Steps that change a ticket never fall back to someone else's record.

run_20261206_204719_1738: 'New' failed, so Assign saved existing ticket 11186.
run_20261206_210402_8720: View fell back to 11186's grid row and *remembered* it as this run's
record, so Assign + Status changed 11186. Only read-only steps may open the first grid row, and
what they open is never remembered.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.runners import common_actions
from app.runners.common_actions import open_current_record


class FakePage:
    async def wait_for_load_state(self, *_):
        return None


def make_ctx(state):
    return SimpleNamespace(state=state, step=SimpleNamespace(module="incident"), page=FakePage(),
                           runner=SimpleNamespace(session=SimpleNamespace(step_timeout_s=20)), params={},
                           profile={})


@pytest.fixture
def grid_with_only_someone_elses_ticket(monkeypatch):
    async def first_grid_row(page, timeout_ms, has_text=None):
        return None if has_text else "row-11186"     # this run's subject is not in the grid
    async def nothing(*_, **__):
        return None
    async def key(_row):
        return "11186"
    monkeypatch.setattr(common_actions, "first_grid_row", first_grid_row)
    monkeypatch.setattr(common_actions, "row_key", key)
    for name in ("open_grid_row", "open_workspace", "find_field"):
        monkeypatch.setattr(common_actions, name, nothing)
    async def no_tab(*_):
        return False
    monkeypatch.setattr(common_actions, "open_tab", no_tab)


async def test_changing_steps_refuse_without_this_runs_record():
    with pytest.raises(LookupError, match="not changing an existing ticket"):
        await open_current_record(make_ctx({}))


async def test_view_fallback_is_labelled_and_never_remembered(grid_with_only_someone_elses_ticket):
    state = {"incident": {"subject": "[AUTO-TEST] Sentinel run_x incident"}}
    opened = await open_current_record(make_ctx(state), own_only=False)
    assert opened.startswith("existing record 11186") and "was not in the grid" in opened
    assert "record_key" not in state["incident"]
    with pytest.raises(LookupError, match="was not found in the workspace grid"):
        await open_current_record(make_ctx(state))              # Assign / Status refuse 11186
