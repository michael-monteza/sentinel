"""Integration: template upload, local runs + WebSocket streaming, server/agent polling flow."""
from __future__ import annotations

import asyncio
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.agent import Agent
from app.main import create_app
from tests._server_helpers import (
    PASSWORD, SHEET, TOKEN, FakeExecutor, db_bytes, make_settings, run_body, upload_files, wait_for,
)

AUTH = {"X-Agent-Token": TOKEN, "X-Agent-Id": "lan-agent-1"}


async def upload(client, baseline_path) -> str:
    r = await client.post("/api/templates/upload", files=upload_files(baseline_path))
    assert r.status_code == 201, r.text
    return r.json()["template_id"]


async def test_template_upload_returns_detected_sheets(tmp_path, app_client, baseline_path):
    _, client = await app_client(make_settings(tmp_path), FakeExecutor())
    r = await client.post("/api/templates/upload", files=upload_files(baseline_path))
    body = r.json()
    assert r.status_code == 201 and body["total_steps"] == 58 and len(body["sheets"]) == 8
    assert {"name": " Service Request (ResolverTechn", "steps": 7} .items() <= \
        next(s for s in body["sheets"] if s["name"].startswith(" Service")).items()
    tpl = (await client.get(f"/api/templates/{body['template_id']}")).json()
    assert "path" not in tpl and tpl["total_steps"] == 58
    bad = await client.post("/api/templates/upload", files={"file": ("x.xlsx", b"not a zip", "x/y")})
    assert bad.status_code == 400
    assert (await client.post("/api/templates/upload", files={"file": ("x.csv", b"a,b", "text/csv")}
                              )).status_code == 400


async def test_run_validation_errors(tmp_path, app_client, baseline_path):
    _, client = await app_client(make_settings(tmp_path), FakeExecutor())
    tid = await upload(client, baseline_path)
    no_creds = run_body(tid, credentials={})
    assert (await client.post("/api/runs/start", json=no_creds)).status_code == 400
    assert "not found" in (await client.post("/api/runs/start", json=run_body(
        tid, sheets=["Nope"]))).json()["detail"]
    assert (await client.post("/api/runs/start", json=run_body("tpl_missing"))).status_code == 400
    assert (await client.get("/api/runs/does_not_exist")).status_code == 404


async def test_local_run_locks_per_target_url_and_can_be_aborted(tmp_path, app_client, baseline_path):
    gate = asyncio.Event()
    executor = FakeExecutor(steps=3, gate=gate)
    _, client = await app_client(make_settings(tmp_path), executor)
    tid = await upload(client, baseline_path)
    first = (await client.post("/api/runs/start", json=run_body(tid))).json()
    assert first["status"] == "RUNNING" and first["ws_url"] == f"/ws/logs/{first['run_id']}"
    same = await client.post("/api/runs/start", json=run_body(
        tid, target_url="HTTPS://itsm-a.example.test/HEAT/Default.aspx#42"))
    assert same.status_code == 409 and same.json()["detail"]["active_run_id"] == first["run_id"]
    other = await client.post("/api/runs/start", json=run_body(
        tid, target_url="https://itsm-b.example.test/HEAT/"))
    assert other.status_code == 202                                  # different URL runs in parallel
    await asyncio.wait_for(executor.started.wait(), 5)
    stopped = (await client.post(f"/api/runs/{first['run_id']}/stop")).json()
    assert stopped["status"] == "ABORTED"
    gate.set()
    second = other.json()["run_id"]
    run = await wait_for(lambda: _terminal(client, second))
    assert run["status"] == "COMPLETED" and run["totals"]["passed"] == 3
    again = await client.post("/api/runs/start", json=run_body(tid))  # lock released by the abort
    assert again.status_code == 202
    await wait_for(lambda: _terminal(client, again.json()["run_id"]))


async def _terminal(client, run_id):
    run = (await client.get(f"/api/runs/{run_id}")).json()
    return run if run["status"] in ("COMPLETED", "FAILED", "ABORTED") else None


async def test_executor_crash_marks_run_failed(tmp_path, app_client, baseline_path):
    _, client = await app_client(make_settings(tmp_path), FakeExecutor(fail=True))
    tid = await upload(client, baseline_path)
    run_id = (await client.post("/api/runs/start", json=run_body(tid))).json()["run_id"]
    run = await wait_for(lambda: _terminal(client, run_id))
    assert run["status"] == "FAILED" and "browser crashed" in run["error"]


def test_websocket_streams_events_and_report_downloads(tmp_path, baseline_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings, FakeExecutor(steps=2))) as client:
        tid = client.post("/api/templates/upload", files=upload_files(baseline_path)).json()["template_id"]
        run_id = client.post("/api/runs/start", json=run_body(tid)).json()["run_id"]
        events = []
        with client.websocket_connect(f"/ws/logs/{run_id}") as ws:
            while True:
                event = ws.receive_json()
                events.append(event)
                if event.get("final"):
                    break
        statuses = [e["status"] for e in events]
        assert statuses.count("PASSED") == 2 and statuses.count("RUNNING") == 2
        assert events[-1]["run_status"] == "COMPLETED"
        assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
        passed = [e for e in events if e["status"] == "PASSED"]
        assert passed[0]["sheet"] == SHEET and passed[0]["step_no"] == 1
        shot = passed[0]["screenshot_url"]
        assert shot == f"/artifacts/screenshots/{run_id}/incident_step_1_pass.png"
        assert client.get(shot).content.startswith(b"\x89PNG")
        report = client.get(f"/api/runs/{run_id}/export")
        assert report.status_code == 200 and report.content.startswith(b"PK")
        wb = load_workbook(BytesIO(report.content))
        assert "Evidence" in wb.sheetnames and wb[SHEET].title == SHEET
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["report_ready"] and run["event_counts"]["PASSED"] == 2
        with client.websocket_connect(f"/ws/logs/{run_id}") as ws:      # replay after the run
            assert ws.receive_json()["seq"] == events[0]["seq"]
        assert client.get("/artifacts/sentinel.db").status_code == 404  # DB is never served
    assert PASSWORD.encode() not in db_bytes(settings)                  # credentials never persisted


def test_websocket_unknown_run_is_closed(tmp_path):
    from starlette.websockets import WebSocketDisconnect
    with TestClient(create_app(make_settings(tmp_path), FakeExecutor())) as client:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws/logs/run_nope") as ws:
                ws.receive_json()
        assert exc.value.code == 4404


async def test_agent_routes_need_server_mode_and_token(tmp_path, app_client):
    _, local = await app_client(make_settings(tmp_path / "l"), FakeExecutor())
    assert (await local.post("/api/agent/poll", headers=AUTH)).status_code == 404
    _, server = await app_client(make_settings(tmp_path / "s", mode="server"), FakeExecutor())
    assert (await server.post("/api/agent/poll")).status_code == 401
    assert (await server.post("/api/agent/poll", headers={"X-Agent-Token": "wrong"})).status_code == 401
    assert (await server.post("/api/agent/poll", headers=AUTH)).status_code == 204


def agent_for(app, tmp_path, executor, **kw) -> Agent:
    settings = make_settings(tmp_path / "agent_side", mode="agent",
                             agent_server_url="http://testserver", agent_poll_interval_s=0.01)
    return Agent(settings, transport=httpx.ASGITransport(app), executor=executor,
                 agent_id="lan-agent-1", **kw)


async def test_server_queues_and_agent_executes_remotely(tmp_path, app_client, baseline_path):
    server_settings = make_settings(tmp_path / "server", mode="server")
    server_exec = FakeExecutor()
    app, client = await app_client(server_settings, server_exec)
    tid = await upload(client, baseline_path)
    started = (await client.post("/api/runs/start", json=run_body(tid))).json()
    assert started["status"] == "PENDING" and started["mode"] == "server"
    run_id = started["run_id"]
    blocked = await client.post("/api/runs/start", json=run_body(tid))
    assert blocked.status_code == 409                                  # lock holds while queued
    agent_exec = FakeExecutor(steps=2)
    agent = agent_for(app, tmp_path, agent_exec)
    try:
        assert await agent.run_once() == run_id
        assert await agent.run_once() is None                          # queue drained -> 204
    finally:
        await agent.aclose()
    job = agent_exec.jobs[0]
    assert job.credentials.username == "analyst1" and job.credentials.has_ui_login
    assert job.template_path.read_bytes() == baseline_path.read_bytes()
    assert server_exec.jobs == []                                      # server never ran Playwright
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert run["status"] == "COMPLETED" and run["agent_id"] == "lan-agent-1"
    assert run["totals"]["passed"] == 2 and run["report_ready"]
    proof = server_settings.screenshots_dir / run_id / "incident_step_1_pass.png"
    assert proof.is_file()                                             # uploaded to the server
    events = (await client.get(f"/api/runs/{run_id}/events", params={"status": "PASSED"})).json()
    assert events[0]["screenshot_url"] == f"/artifacts/screenshots/{run_id}/incident_step_1_pass.png"
    report = await client.get(f"/api/runs/{run_id}/export")
    wb = load_workbook(BytesIO(report.content))
    assert wb["Evidence"].max_row >= 3                                  # header + 2 proofs
    assert PASSWORD.encode() not in db_bytes(server_settings)


async def test_server_stop_aborts_the_agent_run(tmp_path, app_client, baseline_path):
    app, client = await app_client(make_settings(tmp_path / "server", mode="server"), FakeExecutor())
    tid = await upload(client, baseline_path)
    run_id = (await client.post("/api/runs/start", json=run_body(tid, credentials={}))).json()["run_id"]
    gate = asyncio.Event()
    agent_exec = FakeExecutor(steps=3, gate=gate)
    from app.core.run_models import RunCredentials
    agent = agent_for(app, tmp_path, agent_exec,
                      credentials=RunCredentials(username="lan-user", password="lan-pass"))
    try:
        payload = await agent.poll()
        assert payload["credentials"] is None                           # nothing typed on the server
        task = asyncio.create_task(agent.execute(payload))
        await asyncio.wait_for(agent_exec.started.wait(), 5)
        assert (await client.post(f"/api/runs/{run_id}/stop")).json()["status"] == "ABORTED"
        gate.set()
        assert await asyncio.wait_for(task, 10) == "ABORTED"
    finally:
        await agent.aclose()
    assert agent_exec.jobs[0].credentials.username == "lan-user"        # agent's own .env creds
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert run["status"] == "ABORTED"
    late = await client.post("/api/agent/events", headers=AUTH,
                             json={"run_id": run_id, "events": [{"status": "PASSED"}]})
    assert late.json() == {"accepted": 0, "abort": True}


async def test_agent_screenshot_upload_is_validated(tmp_path, app_client, baseline_path):
    app, client = await app_client(make_settings(tmp_path, mode="server"), FakeExecutor())
    tid = await upload(client, baseline_path)
    run_id = (await client.post("/api/runs/start", json=run_body(tid))).json()["run_id"]
    assert (await client.post("/api/agent/poll", headers=AUTH)).status_code == 200

    async def send(name, data):
        return await client.post("/api/agent/upload-screenshot", headers=AUTH,
                                 data={"run_id": run_id}, files={"file": (name, data, "image/png")})
    assert (await send("x.png", b"GIF89a")).status_code == 400
    assert (await send("evil.exe", b"\x89PNG\r\n\x1a\n")).status_code == 400
    ok = await send("../../escape.png", b"\x89PNG\r\n\x1a\n...")
    assert ok.status_code == 201 and ok.json()["screenshot_url"] == f"/artifacts/screenshots/{run_id}/escape.png"
    assert (await client.post("/api/agent/upload-screenshot", headers=AUTH, data={"run_id": "nope"},
                              files={"file": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")})).status_code == 409
