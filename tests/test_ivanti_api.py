"""Offline tests for the async Ivanti client and ops (httpx.MockTransport, no network)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx
import pytest

from app.core import ivanti_ops as ops
from app.core.ivanti_api import (
    IvantiClient, IvantiError, IvantiNotFound, IvantiRetryable, is_record_not_found,
)
from app.core.ivanti_config import IvantiConfig, host_slug, normalize_base_url
from tests._fake_ivanti import FakeIvanti, ism_4000

KEY = "SECRET-KEY-0123456789"
BASE = "http://itsm.example.test/HEAT/Default.aspx#1794380019721"


def make(fake: FakeIvanti, **cfg) -> tuple[IvantiClient, list[float]]:
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)
    conf = IvantiConfig(**{"base_url": BASE, "api_key": KEY, **cfg})
    return IvantiClient(conf, transport=fake.transport(), sleep=sleep), sleeps


# ---------------------------------------------------------------- config / URL handling
@pytest.mark.parametrize("raw,expected", [
    (BASE, "http://itsm.example.test/HEAT"),
    ("https://tenant.ivanticloud.com/", "https://tenant.ivanticloud.com"),
    ("tenant.ivanticloud.com", "https://tenant.ivanticloud.com"),
    ("HTTPS://Host:8443/HEAT/?x=1", "https://Host:8443/HEAT"),
])
def test_normalize_base_url_on_prem_and_cloud(raw, expected):
    assert normalize_base_url(raw) == expected


def test_config_hides_secrets_and_infers_auth_mode():
    cfg = IvantiConfig.from_payload({"base_url": BASE, "username": "u", "password": "p@ss"})
    assert cfg.auth_mode == "session" and cfg.has_credentials
    assert "p@ss" not in repr(cfg) and KEY not in repr(IvantiConfig(BASE, api_key=KEY))
    assert IvantiConfig.from_payload({"base_url": BASE}).auth_mode == "none"
    assert host_slug(BASE) == "itsm_example_test"


def test_open_client_falls_back_to_ui_only_without_credentials(caplog):
    with caplog.at_level(logging.INFO):
        assert ops.open_client(IvantiConfig.from_payload({"base_url": BASE})) is None
        assert ops.open_client(None) is None
    assert "UI-only" in caplog.text


# ---------------------------------------------------------------- auth modes
async def test_api_key_header_and_on_prem_path():
    fake = FakeIvanti({"Incidents": [{"RecId": "A", "Subject": "x"}]})
    api, _ = make(fake)
    async with api:
        await api.search("Incidents", "Subject", "x")
    req = fake.calls[0]
    assert req.headers["Authorization"] == f"rest_api_key={KEY}"
    assert req.url.path == "/HEAT/api/odata/businessobject/Incidents"


async def test_session_login_and_relogin_on_401():
    fake = FakeIvanti({"Incidents": [{"RecId": "A", "Subject": "x"}]})
    api, _ = make(fake, auth_mode="session", api_key="", username="svc", password="pw", role="Admin")
    async with api:
        await api.search("Incidents", "Subject", "x")
        fake.fail_next.append(httpx.Response(401))
        assert await api.search("Incidents", "Subject", "x")
    logins = [r for r in fake.calls if r.url.path.endswith("/authentication/login")]
    assert len(logins) == 2
    assert logins[0].read() == b'{"tenant":"itsm.example.test","username":"svc","password":"pw","role":"Admin"}'
    assert fake.requests("GET")[-1].headers["Authorization"] == "tenant#SESSION-123"


async def test_session_login_failure_never_echoes_password():
    fake = FakeIvanti()
    fake.hooks["/HEAT/api/rest"] = lambda r: httpx.Response(400, text="bad password pw-secret")
    api, _ = make(fake, auth_mode="session", api_key="", username="svc", password="pw-secret")
    async with api:
        with pytest.raises(IvantiError) as err:
            await api.query("Incidents")
    assert "pw-secret" not in str(err.value)


# ---------------------------------------------------------------- 204 / ISM_4000 / paging guardrails
async def test_search_http_204_means_empty_list():
    fake = FakeIvanti({"Incidents": [{"RecId": "A", "Subject": "other"}]})
    api, _ = make(fake)
    async with api:
        assert await api.search("Incidents", "Subject", "O'Brien") == []
    assert fake.calls[0].url.params["$filter"] == "Subject eq 'O''Brien'"


async def test_top_is_capped_at_100():
    fake = FakeIvanti({"CIs": [{"RecId": f"R{i:03}"} for i in range(5)]})
    api, _ = make(fake)
    async with api:
        assert len(await api.query("CIs", top=5000)) == 5   # fake rejects $top > 100 with ISM_4000
    assert fake.calls[0].url.params["$top"] == "100"


async def test_query_all_pages_with_skip_and_orderby():
    fake = FakeIvanti({"CIs": [{"RecId": f"R{i:03}"} for i in range(250)]})
    api, _ = make(fake)
    async with api:
        rows = await api.query_all("CIs")
    assert len(rows) == 250
    assert [c.url.params.get("$skip") for c in fake.calls] == [None, "100", "200"]
    assert all(c.url.params["$orderby"] == "RecId" for c in fake.calls)


@pytest.mark.parametrize("response,expected", [
    (ism_4000("Invalid key"), True),
    (ism_4000("Record 'X' cannot be found in the business object 'CI#Computer'"), True),
    (httpx.Response(404), True),
    (ism_4000("You cannot query more than 100 records"), False),
    (httpx.Response(400, json={"code": "ISM_4001", "message": ["Invalid key"]}), False),
    (httpx.Response(400, text="not json"), False),
    (httpx.Response(200, json={}), False),
])
def test_is_record_not_found_only_for_confirmed_messages(response, expected):
    assert is_record_not_found(response) is expected


async def test_missing_recid_ism_4000_maps_to_not_found():
    fake = FakeIvanti({"Incidents": [{"RecId": "A"}]})
    api, _ = make(fake)
    async with api:
        assert await api.get_by_recid("Incidents", "GONE") is None
        with pytest.raises(IvantiNotFound):
            await api.update("Incidents", "GONE", {"Status": "Closed"})
        assert await api.delete("Incidents", "A") is True
        assert await api.delete("Incidents", "A") is False       # already gone
        fake.fail_next.append(httpx.Response(403, text="forbidden"))
        with pytest.raises(IvantiError):
            await api.delete("Incidents", "B")


async def test_other_ism_4000_is_a_real_error():
    fake = FakeIvanti()
    fake.fail_next.append(ism_4000("Field 'Status' has an invalid value"))
    api, _ = make(fake)
    async with api:
        with pytest.raises(IvantiError) as err:
            await api.update("Incidents", "A", {"Status": "Nope"})
    assert not isinstance(err.value, IvantiNotFound)


async def test_describe_fields_falls_back_to_sample_when_metadata_404():
    fake = FakeIvanti({"Incidents": [{"RecId": "A", "Subject": "s", "@odata.etag": "x"}]})
    api, _ = make(fake)
    async with api:
        assert await api.describe_fields("Incidents") == ("sample", ["RecId", "Subject"])
        assert await api.describe_fields("Empty") == ("empty", [])


# ---------------------------------------------------------------- retries / guarded POST
async def test_get_retries_5xx_and_honours_retry_after():
    fake = FakeIvanti({"Incidents": [{"RecId": "A", "Subject": "x"}]})
    fake.fail_next += [httpx.Response(503), httpx.Response(429, headers={"Retry-After": "7"}),
                       httpx.ReadTimeout("slow")]
    api, sleeps = make(fake)
    async with api:
        assert await api.search("Incidents", "Subject", "x")
    assert sleeps == [1.0, 7.0, 4.0] and api.stats["retries"] == 3


async def test_post_is_never_blindly_retried():
    fake = FakeIvanti()
    fake.fail_next.append(httpx.Response(503))
    api, sleeps = make(fake)
    async with api:
        with pytest.raises(IvantiRetryable):
            await api.create("Incidents", {"Subject": "s"})
    assert len(fake.requests("POST")) == 1 and sleeps == []


async def test_guarded_create_matches_post_that_landed_despite_timeout():
    fake = FakeIvanti({"Incidents": [{"RecId": "LANDED", "Subject": "[AUTO-TEST] a"}]})
    fake.fail_next.append(httpx.ReadTimeout("lost response"))
    api, _ = make(fake)
    async with api:
        outcome, rec = await ops.guarded_create(api, "Incidents", {"Subject": "[AUTO-TEST] a"},
                                                "Subject", "[AUTO-TEST] a")
    assert (outcome, rec["RecId"]) == ("matched", "LANDED")
    assert len(fake.requests("POST")) == 1                      # no duplicate POST


async def test_guarded_create_reposts_only_after_search_miss():
    fake = FakeIvanti()
    fake.fail_next.append(httpx.ConnectError("reset"))
    api, _ = make(fake)
    async with api:
        outcome, rec = await ops.guarded_create(api, "Incidents", {"Subject": "s"}, "Subject", "s")
    assert outcome == "created" and rec["RecId"].startswith("REC")
    assert [r.method for r in fake.calls] == ["POST", "GET", "POST"]


# ---------------------------------------------------------------- template params / picklists / email
async def test_template_params_204_and_names():
    fake = FakeIvanti({"ServiceReqTemplates": [{"RecId": "OFF1", "Name": "New Laptop"}],
                       "ServiceReqTemplateParams": [
                           {"RecId": "P1", "ParentLink_RecID": "OFF1", "DisplayName": "Model", "Required": True},
                           {"RecId": "P2", "ParentLink_RecID": "OFF1", "Name": "Justification"},
                           {"RecId": "P3", "ParentLink_RecID": "OTHER", "Name": "Nope"}]})
    api, _ = make(fake)
    async with api:
        offering = await ops.find_offering(api, "New Laptop")
        params = await ops.fetch_template_params(api, offering["RecId"])
        assert await ops.fetch_template_params(api, "NO-SUCH") == []          # 204
    assert [(p.name, p.required) for p in params] == [("Model", True), ("Justification", False)]


async def test_picklist_values_distinct_and_validation():
    fake = FakeIvanti({"Frs_def_Statuss": [{"RecId": "1", "Status": "Active"},
                                           {"RecId": "2", "Status": "Closed"},
                                           {"RecId": "3", "Status": "Active"}, {"RecId": "4", "Status": ""}]})
    api, _ = make(fake)
    async with api:
        assert await ops.picklist_values(api, "Frs_def_Statuss", "Status") == ["Active", "Closed"]
        assert await ops.is_valid_pick(api, "Frs_def_Statuss", "Status", "Closed") is True
        assert await ops.is_valid_pick(api, "Frs_def_Statuss", "Status", "Bogus") is False


async def test_journal_email_polls_until_outgoing_email_appears():
    fake = FakeIvanti()
    email = {"RecId": "E1", "ParentLink_RecID": "INC1", "Subject": "Incident 10492 logged",
             "CreatedDateTime": "2026-12-05T22:50:30Z"}
    api, sleeps = make(fake)

    async def sleep(s: float) -> None:
        sleeps.append(s)
        fake.data.setdefault("Journal__Emails", []).append(email)   # email arrives while waiting
    api.sleep = sleep
    since = datetime(2026, 12, 5, 22, 50, tzinfo=timezone.utc)
    async with api:
        check = await ops.verify_journal_email(api, "INC1", subject_contains="10492", since=since,
                                               timeout=30, poll_interval=2)
        late = await ops.verify_journal_email(api, "INC1", since=datetime(2027, 1, 1, tzinfo=timezone.utc),
                                              timeout=0)
    assert check.found and check.attempts == 2 and sleeps == [2]
    assert not late.found
