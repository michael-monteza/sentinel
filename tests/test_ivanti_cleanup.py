"""Safety rules of marker-scoped cleanup (ported from rosetta/tests/test_cleanup.py)."""
from __future__ import annotations

import pytest

from app.core import ivanti_ops as ops
from app.core.ivanti_api import IvantiClient
from app.core.ivanti_config import IvantiConfig
from tests._fake_ivanti import FakeIvanti

M = "[AUTO-TEST]"


def rec(rid: str, subject: str = f"{M} Sentinel run_1 incident") -> dict:
    return {"RecId": rid, "Subject": subject}


def client(fake: FakeIvanti) -> IvantiClient:
    return IvantiClient(IvantiConfig("http://x.test/HEAT", api_key="k"), transport=fake.transport())


async def test_dry_run_lists_but_never_deletes():
    fake = FakeIvanti({"Incidents": [rec("A"), rec("B")]})
    async with client(fake) as api:
        res = await ops.cleanup_marked(api, "Incidents", "Subject", M, mode="startswith",
                                       dry_run=True, confirm=lambda r: True)
    assert [r["RecId"] for r in res.found] == ["A", "B"] and fake.requests("DELETE") == []


async def test_unmarked_records_survive_even_if_server_filter_is_loose():
    fake = FakeIvanti({"Incidents": [rec("A"), rec("X", "Real user ticket"), rec("Y", f"Re: {M}")]},
                      loose_filter=True)
    async with client(fake) as api:
        res = await ops.cleanup_marked(api, "Incidents", "Subject", M, mode="startswith",
                                       dry_run=False, confirm=lambda r: True)
    assert res.deleted == ["A"] and {r["RecId"] for r in fake.data["Incidents"]} == {"X", "Y"}


async def test_no_confirmation_no_delete_and_async_confirm_supported():
    fake = FakeIvanti({"Incidents": [rec("A")]})

    async def deny(records):
        return False
    async with client(fake) as api:
        res = await ops.cleanup_marked(api, "Incidents", "Subject", M, mode="startswith",
                                       dry_run=False, confirm=deny)
    assert res.deleted == [] and fake.requests("DELETE") == []


@pytest.mark.parametrize("marker", ["", "  ", "[A]"])
async def test_refuses_empty_or_short_marker(marker):
    fake = FakeIvanti({"Incidents": [rec("A")]})
    async with client(fake) as api:
        with pytest.raises(ops.CleanupRefused):
            await ops.cleanup_marked(api, "Incidents", "Subject", marker, dry_run=False,
                                     confirm=lambda r: True)
    assert fake.calls == []


async def test_refuses_when_more_than_max_records_match():
    fake = FakeIvanti({"Incidents": [rec(f"R{i}") for i in range(5)]})
    async with client(fake) as api:
        with pytest.raises(ops.CleanupRefused):
            await ops.cleanup_marked(api, "Incidents", "Subject", M, mode="startswith",
                                     dry_run=False, confirm=lambda r: True, max_records=3)
    assert fake.requests("DELETE") == []


async def test_deletes_past_one_page_without_skip_in_delete_loop():
    fake = FakeIvanti({"Incidents": [rec(f"R{i:03}") for i in range(230)]
                       + [rec("KEEP", "Printer jam")]})
    asked: list[int] = []
    async with client(fake) as api:
        res = await ops.cleanup_marked(api, "Incidents", "Subject", M, mode="startswith",
                                       dry_run=False, confirm=lambda r: asked.append(len(r)) or True)
    assert asked == [230] and len(res.deleted) == 230
    assert [r["RecId"] for r in fake.data["Incidents"]] == ["KEEP"]
    gets = fake.requests("GET")
    listing, delete_rounds = gets[:3], gets[3:]
    assert [g.url.params.get("$skip") for g in listing] == [None, "100", "200"]
    assert delete_rounds and all("$skip" not in g.url.params for g in delete_rounds)


async def test_failed_delete_is_reported_once_and_loop_terminates():
    import httpx
    fake = FakeIvanti({"Incidents": [rec("OK"), rec("BAD")]})
    fake.hooks["/HEAT/api/odata/businessobject/Incidents('BAD')"] = \
        lambda r: httpx.Response(403, text="forbidden") if r.method == "DELETE" else None
    async with client(fake) as api:
        res = await ops.cleanup_marked(api, "Incidents", "Subject", M, mode="startswith",
                                       dry_run=False, confirm=lambda r: True)
    assert res.deleted == ["OK"] and [f[0] for f in res.failed] == ["BAD"]
    assert sum(1 for r in fake.requests("DELETE") if "BAD" in str(r.url)) == 1


async def test_eq_mode_requires_exact_marker_value():
    fake = FakeIvanti({"CI__Computers": [{"RecId": "A", "ivnt_LastImportSource": "Sentinel-UAT"},
                                         {"RecId": "B", "ivnt_LastImportSource": "Sentinel-UAT-2"}]},
                      loose_filter=True)
    async with client(fake) as api:
        res = await ops.cleanup_marked(api, "CI__Computers", "ivnt_LastImportSource", "Sentinel-UAT",
                                       dry_run=False, confirm=lambda r: True)
    assert res.deleted == ["A"]
