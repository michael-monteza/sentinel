"""Dashboard support: index served at /, preset workbooks, planned steps, encoded proof names."""
from __future__ import annotations

import shutil

from app.core.templates import preset_id
from tests._server_helpers import FakeExecutor, make_settings, run_body, wait_for

INDEX_MARKERS = ("cdn.tailwindcss.com", "/ws/logs/", "/api/runs/start", "/api/templates/upload",
                 "Download UAT Report (.xlsx)", "Auto-Cleanup", "Schema Drift", 'id="lightbox"')


async def test_dashboard_is_served_at_root(tmp_path, app_client):
    _, client = await app_client(make_settings(tmp_path), FakeExecutor())
    r = await client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert all(m in r.text for m in INDEX_MARKERS)
    assert r.text.count("localStorage.setItem") == 1                    # one place persists prefs ...
    assert '["targetUrl", "profileSel"].forEach' in r.text              # ... and only these two fields


async def test_preset_templates_registered_and_planned_steps_stored(tmp_path, app_client, baseline_path):
    settings = make_settings(tmp_path)
    settings.templates_dir.mkdir(parents=True)
    shutil.copy(baseline_path, settings.templates_dir / baseline_path.name)
    (settings.templates_dir / "~$lockfile.xlsx").write_bytes(b"junk")
    _, client = await app_client(settings, FakeExecutor())
    templates = (await client.get("/api/templates")).json()
    assert [(t["id"], t["preset"], t["total_steps"]) for t in templates] == [
        (preset_id(baseline_path), True, 58)]
    started = (await client.post("/api/runs/start", json=run_body(
        templates[0]["id"], sheets=["Incident (Self-Service)", "IT Asset Management"]))).json()
    run = await wait_for(lambda: _done(client, started["run_id"]))
    assert run["request"]["planned_steps"] == 5 + 6
    assert "profile" not in run["request"] and "password" not in str(run["request"])


async def _done(client, run_id):
    run = (await client.get(f"/api/runs/{run_id}")).json()
    return run if run["status"] == "COMPLETED" else None


async def test_proof_names_with_special_characters_are_served(tmp_path, app_client, baseline_path):
    settings = make_settings(tmp_path)
    _, client = await app_client(settings, FakeExecutor())
    from app.core.orchestrator import Orchestrator   # URL rewrite used for every event
    orch: Orchestrator = client._transport.app.state.orchestrator   # type: ignore[attr-defined]
    folder = settings.screenshots_dir / "run_x"
    folder.mkdir(parents=True)
    (folder / "Incident_(Self)_1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    url = orch.public_screenshot("run_x", (folder / "Incident_(Self)_1.png").as_uri())
    assert url == "/artifacts/screenshots/run_x/Incident_%28Self%29_1.png"
    assert (await client.get(url)).status_code == 200
    assert orch.public_screenshot("run_x", "file:///elsewhere/missing.png") == "file:///elsewhere/missing.png"


async def test_vendored_tailwind_is_served_for_offline_use(tmp_path, app_client):
    web = tmp_path / "web"
    (web / "vendor").mkdir(parents=True)
    (web / "index.html").write_text("<html>dash</html>", encoding="utf-8")
    _, client = await app_client(make_settings(tmp_path, web_dir=web), FakeExecutor())
    assert (await client.get("/vendor/tailwind.js")).status_code == 404     # not bundled yet
    (web / "vendor" / "tailwind.js").write_text("window.tailwind={};", encoding="utf-8")
    r = await client.get("/vendor/tailwind.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]


def test_index_prefers_local_tailwind_then_cdn():
    from app.core.settings import PROJECT_ROOT
    html = (PROJECT_ROOT / "app" / "web" / "index.html").read_text(encoding="utf-8")
    assert html.index('src="/vendor/tailwind.js"') < html.index("cdn.tailwindcss.com")


async def test_preset_removed_from_disk_is_unregistered(tmp_path, baseline_path):
    from app.core.database import Database
    from app.core.templates import register_presets
    folder = tmp_path / "templates"
    folder.mkdir()
    shutil.copy(baseline_path, folder / baseline_path.name)
    db = await Database(tmp_path / "s.db").connect()
    try:
        assert await register_presets(db, folder) == [preset_id(baseline_path)]
        (folder / baseline_path.name).unlink()
        await register_presets(db, folder)
        assert await db.list_templates() == []
    finally:
        await db.close()
