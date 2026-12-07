"""Read-only inspection tour of a HEAT instance: page captures of the screens Sentinel drives.

    python -m app.inspect_tour <HEAT base URL> [--minutes 10]

Opens a visible browser; the user signs in by hand (Sentinel never types a password). Then the
tour opens workspaces, a New Incident form (never saved), the Customer lookup window (Cancel),
an existing incident's child tabs and Link dialog (Cancel), and the New menus of Service Request
and CI. It never clicks Save, OK, Use Selected or Link-confirm. Captures go to
artifacts/inspection/<timestamp>/ (screenshot + ``_page.txt`` + ``_page.html.gz``).
"""
from __future__ import annotations

import argparse
import asyncio
import re
from datetime import datetime
from pathlib import Path

from playwright.async_api import Page, async_playwright

from app.runners.heat_forms import wait_new_record_form
from app.runners.heat_lookup import open_link_dialog, search_window
from app.runners.heat_ui import field_by_name, open_tab
from app.runners.page_capture import capture_page, save_screenshot
from app.runners.ui_helpers import any_text, click_text, first_grid_row, first_visible, frames_of, open_grid_row

OUT_ROOT = Path(__file__).resolve().parent.parent / "artifacts" / "inspection"
CANCEL = re.compile(r"^\s*(cancel|close)\s*$", re.I)


class Tour:
    def __init__(self, page: Page, out: Path):
        self.page, self.out, self.log = page, out, []

    async def shot(self, name: str, note: str = "") -> None:
        png = self.out / f"{name}.png"
        await save_screenshot(self.page, png, 15_000)
        await capture_page(self.page, png, note)
        self.log.append(f"captured {name}: {note}")
        print(f"  captured {name}", flush=True)

    async def stage(self, name: str, coro) -> None:
        print(f"- {name}", flush=True)
        try:
            await coro
        except Exception as e:  # noqa: BLE001 - one stage failing must not stop the tour
            self.log.append(f"FAILED {name}: {type(e).__name__}: {e}")
            print(f"  failed: {e}", flush=True)
            await self.shot(f"{name}_failed", f"{type(e).__name__}: {e}")
        await self.cancel_window()          # never leave a modal over the next stage

    async def cancel_window(self) -> None:
        for frame in frames_of(self.page):
            win = await first_visible([frame.locator(".x-link-search-advanced-window:visible, .x-window:visible")])
            if win is None:
                continue
            btn = await first_visible([win.get_by_text(CANCEL), win.locator(".x-tool-close")])
            await (btn.click() if btn is not None else self.page.keyboard.press("Escape"))
            await self.page.wait_for_timeout(800)
            return

    async def workspace(self, name: str) -> None:
        if not await open_tab(self.page, re.compile(rf"^\s*{name}\s+saved search", re.I)):
            await click_text(self.page, re.compile(rf"^\s*{re.escape(name)}\s*$", re.I))
        await self.page.wait_for_timeout(4000)

    async def incident_new(self) -> None:
        await self.workspace("Incident")
        await self.shot("incident_workspace")
        await click_text(self.page, any_text("New"), qtip="New")
        if await wait_new_record_form(self.page, 15_000) is None:
            raise LookupError("New Incident form did not draw")
        await self.shot("incident_new_form", "unsaved New Incident form")
        customer = await field_by_name(self.page, "ProfileLink")
        if customer is None:
            raise LookupError("no Customer (ProfileLink) field")
        glass = customer.locator("xpath=ancestor::*[contains(@class,'x-form-field-trigger-wrap')][1]"
                                 "//*[contains(@class,'x-icon-magnifier')]")
        await (glass.first if await glass.count() else customer).click()
        if await search_window(self.page, 25_000) is None:
            raise LookupError("Customer magnifier opened no window in 25 s")
        await self.page.wait_for_timeout(1500)
        await self.shot("incident_customer_lookup", "Customer magnifier window (cancelled)")
        await self.cancel_window()

    async def incident_existing(self) -> None:
        await self.workspace("Incident")
        row = await first_grid_row(self.page, 15_000)
        if row is None:
            raise LookupError("no incident rows")
        await open_grid_row(row)
        await self.page.wait_for_timeout(6000)
        await self.shot("incident_record", "existing incident, read only")
        tabs = []
        for frame in frames_of(self.page):
            tabs += [t.strip() for t in await frame.locator("a.x-flex-tab-right:visible").all_inner_texts()]
        for name in dict.fromkeys(t for t in tabs if t):
            await click_text(self.page, re.compile(rf"^\s*{re.escape(name)}\s*$", re.I))
            await self.page.wait_for_timeout(2500)
            slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
            await self.shot(f"incident_tab_{slug}", f"child tab {name!r}")
            if re.search(r"details", name, re.I) and await open_link_dialog(self.page):
                if await search_window(self.page, 25_000) is None:
                    await self.shot("incident_asset_link_no_window", "LINK clicked, no search window")
                else:
                    await self.page.wait_for_timeout(1500)
                    await self.shot("incident_asset_link_dialog", "Asset LINK window (cancelled)")
                await self.cancel_window()

    async def new_menu(self, module: str, slug: str) -> None:
        await self.workspace(module)
        await self.shot(f"{slug}_workspace")
        await click_text(self.page, any_text("New"), qtip="New")
        await self.page.wait_for_timeout(6000)
        await self.shot(f"{slug}_new", f"after New in {module} (nothing saved)")
        await self.page.keyboard.press("Escape")


async def signed_in_page(context, minutes: int) -> Page:
    """The window showing HEAT's workspace (role label). Sign-in may replace or close the first
    window and open the workspace in a new one, so watch every page of the context."""
    for _ in range(minutes * 60 * 2):
        for candidate in context.pages:
            try:
                if await candidate.locator(".x-role-label").first.is_visible():
                    return candidate
            except Exception:  # noqa: BLE001 - page closing / navigating
                continue
        if not context.pages:
            raise RuntimeError("all browser windows were closed before sign-in finished")
        await asyncio.sleep(0.5)
    raise TimeoutError(f"no signed-in HEAT window after {minutes} min")


async def main(url: str, minutes: int) -> Path:
    out = OUT_ROOT / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(viewport={"width": 1920, "height": 1080}, ignore_https_errors=True)
        page = await context.new_page()
        await page.goto(url)
        print(f"Sign in in the browser window (waiting up to {minutes} min)...", flush=True)
        page = await signed_in_page(context, minutes)
        await page.wait_for_timeout(4000)
        tour = Tour(page, out)
        await tour.shot("home", "after sign-in")
        await tour.stage("incident_new", tour.incident_new())
        await tour.stage("incident_existing", tour.incident_existing())
        await tour.stage("service_request_new", tour.new_menu("Service Request", "service_request"))
        await tour.stage("ci_new", tour.new_menu("CI", "ci"))
        (out / "tour_log.txt").write_text("\n".join(tour.log) + "\n", encoding="utf-8")
        await browser.close()
    print(f"done: {out}", flush=True)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url")
    parser.add_argument("--minutes", type=int, default=10)
    args = parser.parse_args()
    asyncio.run(main(args.url, args.minutes))
