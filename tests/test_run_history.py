"""Run history page: list with disk usage, delete a run, bulk cleanup (dry run, filters, orphans)."""
from __future__ import annotations

import asyncio

from tests._server_helpers import FakeExecutor, make_settings, run_body, upload_files, wait_for


async def _finished_run(client, tid, target="https://itsm-a.example.test/HEAT/") -> str:
    rid = (await client.post("/api/runs/start", json=run_body(tid, target=target))).json()["run_id"]

    async def done():
        r = (await client.get(f"/api/runs/{rid}")).json()
        return r["status"] == "COMPLETED"
    await wait_for(done)
    return rid


async def _setup(tmp_path, app_client, baseline_path, executor=None):
    settings = make_settings(tmp_path)
    app, client = await app_client(settings, executor or FakeExecutor())
    tid = (await client.post("/api/templates/upload", files=upload_files(baseline_path))).json()["template_id"]
    return settings, app, client, tid


async def test_history_lists_disk_usage_and_delete_removes_rows_and_files(tmp_path, app_client, baseline_path):
    settings, _, client, tid = await _setup(tmp_path, app_client, baseline_path)
    rid = await _finished_run(client, tid)
    shots, report = settings.screenshots_dir / rid, settings.reports_dir / f"Sentinel_UAT_Results_{rid}.xlsx"
    assert shots.is_dir() and report.is_file()
    page = (await client.get("/history"))
    assert page.status_code == 200 and "/api/runs/cleanup" in page.text
    hist = (await client.get("/api/history")).json()
    row = hist["runs"][0]
    assert row["id"] == rid and row["deletable"] and row["screenshot_count"] == 2
    assert row["disk_bytes"] > 0 and hist["total_bytes"] == row["disk_bytes"]
    assert "report_path" not in row and "template_path" not in row

    r = await client.delete(f"/api/runs/{rid}")
    assert r.status_code == 200 and r.json()["files"] == 2 and r.json()["events"] > 0
    assert not shots.exists() and not report.exists()
    assert (await client.get(f"/api/runs/{rid}")).status_code == 404
    assert (await client.get(f"/api/runs/{rid}/events")).status_code == 404
    assert (await client.delete("/api/runs/..%2F..%2Fetc")).status_code == 404


async def test_active_run_cannot_be_deleted_or_cleaned(tmp_path, app_client, baseline_path):
    gate = asyncio.Event()
    executor = FakeExecutor(steps=1, gate=gate)
    _, app, client, tid = await _setup(tmp_path, app_client, baseline_path, executor)
    rid = (await client.post("/api/runs/start", json=run_body(tid))).json()["run_id"]
    await asyncio.wait_for(executor.started.wait(), 5)
    assert (await client.delete(f"/api/runs/{rid}")).status_code == 409
    plan = (await client.post("/api/runs/cleanup", json={"all_finished": True})).json()
    assert plan["dry_run"] and rid not in plan["run_ids"]
    assert not (await client.get("/api/history")).json()["runs"][0]["deletable"]
    gate.set()


async def test_cleanup_dry_run_filters_and_only_previewed_items(tmp_path, app_client, baseline_path):
    settings, app, client, tid = await _setup(tmp_path, app_client, baseline_path)
    ids = [await _finished_run(client, tid) for _ in range(3)]          # newest last
    assert (await client.post("/api/runs/cleanup", json={})).status_code == 400
    assert (await client.post("/api/runs/cleanup", json={"statuses": ["RUNNING"]})).status_code == 400

    plan = (await client.post("/api/runs/cleanup", json={"keep_last": 1})).json()
    assert sorted(plan["run_ids"]) == sorted(ids[:2]) and plan["bytes"] > 0
    assert len((await client.get("/api/history")).json()["runs"]) == 3   # dry run deletes nothing
    assert (await client.post("/api/runs/cleanup", json={"older_than_days": 1})).json()["run_ids"] == []
    assert (await client.post("/api/runs/cleanup", json={"statuses": ["FAILED"]})).json()["run_ids"] == []

    orphan = settings.screenshots_dir / "run_20200101_000000_dead"
    orphan.mkdir()
    (orphan / "x.png").write_bytes(b"png")
    (settings.reports_dir / "Sentinel_UAT_Results_run_20200101_000000_dead.xlsx").write_bytes(b"x")
    (settings.reports_dir / "keep_me.xlsx").write_bytes(b"x")
    plan = (await client.post("/api/runs/cleanup", json={"orphans": True})).json()
    assert plan["run_ids"] == [] and plan["orphan_dirs"] == [orphan.name]
    assert plan["orphan_reports"] == ["Sentinel_UAT_Results_run_20200101_000000_dead.xlsx"]

    # The confirmed cleanup deletes only what the preview listed (ids[0]), even if more now match.
    done = (await client.post("/api/runs/cleanup", json={"keep_last": 1, "orphans": True, "dry_run": False,
                                                         "run_ids": [ids[0]], "orphan_dirs": [orphan.name],
                                                         "orphan_reports": []})).json()
    assert done["deleted_runs"] == [ids[0]] and not orphan.exists()
    assert (settings.reports_dir / "Sentinel_UAT_Results_run_20200101_000000_dead.xlsx").exists()
    assert (settings.reports_dir / "keep_me.xlsx").exists()
    left = [r["id"] for r in (await client.get("/api/history")).json()["runs"]]
    assert sorted(left) == sorted(ids[1:])
