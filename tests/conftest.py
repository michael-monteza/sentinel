"""Shared fixtures: baseline NSC workbook, a custom-column mock workbook, PNG proofs."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import pytest_asyncio
from openpyxl import Workbook
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _cached_chromium_executables() -> list[str]:
    """Older Chromium builds already in the local Playwright cache (no download needed)."""
    import os
    root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
                or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ms-playwright")
    patterns = ("chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell*",
                "chromium-*/chrome-*/chrome", "chromium-*/chrome-*/chrome.exe")
    found = [p for pat in patterns for p in sorted(root.glob(pat), reverse=True) if p.is_file()]
    return [str(p) for p in found]


@pytest_asyncio.fixture
async def chromium_browser():
    """Headless Chromium from the local Playwright cache; skips when it cannot launch."""
    from playwright.async_api import async_playwright
    pw = await async_playwright().start()
    browser = None
    errors = []
    for exe in [None, *_cached_chromium_executables()]:
        try:
            browser = await pw.chromium.launch(headless=True, executable_path=exe)
            break
        except Exception as e:  # expected build missing: try any cached build
            errors.append(str(e).splitlines()[0])
    if browser is None:
        await pw.stop()
        pytest.skip(f"Playwright Chromium unavailable: {errors[0]}")
    yield browser
    await browser.close()
    await pw.stop()


@pytest_asyncio.fixture
async def chromium_page(chromium_browser):
    context = await chromium_browser.new_context(viewport={"width": 1920, "height": 1080})
    page = await context.new_page()
    page.set_default_timeout(5000)
    yield page
    await context.close()

FIXTURES = Path(__file__).parent / "fixtures"
BASELINE_NAME = "NSC - ITAM_ITSM Project - Standard UAT Script v1.0.xlsx"


@pytest.fixture(scope="session")
def baseline_path() -> Path:
    path = FIXTURES / BASELINE_NAME
    assert path.is_file(), f"baseline fixture missing: {path}"
    return path


@pytest.fixture
def reports_dir(tmp_path: Path) -> Path:
    return tmp_path / "reports"


@pytest.fixture
def make_png(tmp_path: Path):
    """Factory producing PNG proofs; default is a tall 'full-page' capture."""
    def _make(name: str, size: tuple[int, int] = (1920, 4200), color: str = "steelblue") -> Path:
        path = tmp_path / "shots" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color).save(path)
        return path
    return _make


@pytest.fixture
def custom_workbook(tmp_path: Path) -> Path:
    """Different column names/order, header offsets, whitespace sheet names, TC-ids."""
    wb = Workbook()
    cover = wb.active
    cover.title = "Cover Page"
    cover["A1"] = "Acme Corp - Release 7 UAT"

    summary = wb.create_sheet("Test Summary")
    summary["A1"] = "Release 7 rollup"
    summary.append([])
    summary.append(["Test Area", "Pass", "Fail", "Not Run", "Pass Rate", "Date Tested"])
    summary.append(["Login Flow", 0, 0, 0, None, None])               # fuzzy name match
    summary.append(["RPT", 0, 0, 0, None, None])                      # resolved via alias
    summary.append(["Regression", 0, 0, 0, None, None])               # sheet stays unparsed
    summary.append(["Grand Total", 9, 9, 9, None, None])

    login = wb.create_sheet("  Login Flow  ")
    login.append(["Release 7", None, None, None, None, None, None, None, None])
    login.append(["Test Case ID", "Test Case Name", "Test Scenario", "Test Steps",
                  "Expected Result", "Executed By", "Start Time", "End Time", "Result"])
    login.append(["TC-01", "Open portal", "Portal reachable", "Browse to URL", "Page loads",
                  None, None, None, "Pass"])
    login.append(["TC-02", "Sign in", "Valid login", "Enter creds", "Home shown",
                  None, None, None, None])
    login.append(["TC-03", "Sign out", "Logout", "Click logout", "Login page", None, None, None, None])
    login.append([None, None, None, None, None, None, None, "Pass", "=COUNTIF(I3:I5,\"Pass\")"])
    login.append([None, None, None, None, None, None, None, "Fail", "=COUNTIF(I3:I5,\"Fail\")"])

    reporting = wb.create_sheet("Reporting")
    reporting.append(["Outcome", "#", "Title", "Procedure", "Expected Outcome"])
    reporting.append([None, 1, "Run daily report", "Click Run", "Report renders"])
    reporting.append([None, 2.0, "Export CSV", "Click Export", "CSV downloads"])

    regression = wb.create_sheet("Regression")
    regression.append(["ID", "Test Name", "Instructions", "Verdict"])
    regression.append([1, "Smoke", "Run smoke pack", None])

    notes = wb.create_sheet("Notes")
    notes["B4"] = "Free-form tester notes; no table here."

    path = tmp_path / "custom_uat.xlsx"
    wb.save(path)
    return path


@pytest_asyncio.fixture
async def app_client(tmp_path):
    """Factory: (settings, executor) -> (app, httpx client) with the app lifespan running."""
    import contextlib

    import httpx

    from app.main import create_app
    stack = contextlib.AsyncExitStack()

    async def _make(settings, executor):
        app = create_app(settings, executor)
        await stack.enter_async_context(app.router.lifespan_context(app))
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"))
        return app, client
    yield _make
    await stack.aclose()
