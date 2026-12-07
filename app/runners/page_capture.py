"""Page capture for FAILED steps: what the page really looked like underneath the screenshot.

Writes, next to the step's proof PNG:

* ``<proof>_page.txt``  - per frame: URL, Playwright's ARIA snapshot (exactly what role/label
  locators can see) and a map of visible controls (tag, role, text, aria-label, data-qtip,
  title, placeholder, framework classes, position). Readable as-is to fix locators.
* ``<proof>_page.html.gz`` - the cleaned DOM of every frame (scripts/styles dropped, values of
  hidden and password inputs blanked so session tokens and secrets never reach disk).

Best effort and time-boxed: a capture problem never changes the step result.
"""
from __future__ import annotations

import asyncio
import gzip
import logging
from pathlib import Path
from typing import Optional

from playwright.async_api import Frame, Page

from app.runners.ui_helpers import frames_of

log = logging.getLogger(__name__)
MAX_CONTROLS = 600      # per frame, keeps the text file readable
ARIA_LIMIT = 60_000     # characters of ARIA snapshot per frame
CAPTURE_TIMEOUT_S = 15

CONTROLS_JS = r"""
(max) => {
  const out = [];
  const sel = 'a, button, input, select, textarea, [role], [data-qtip], [title], [onclick], ' +
              'label, .x-btn, .x-tab, .x-grid-row, .x-grid-item, .x-grid3-row, li, th, td';
  const clean = (t, n) => (t || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const keepClass = (c) => String(c || '').split(/\s+/)
      .filter(k => k && !/\d{3,}|ext-gen|ext-comp/i.test(k)).slice(0, 6).join(' ');
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || s.visibility === 'hidden' || s.display === 'none') continue;
    const own = clean([...el.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' '), 60);
    const text = clean(el.innerText, 80);
    if (['TD', 'LI', 'LABEL'].includes(el.tagName) && !own && el.children.length) continue;
    const a = (n) => el.getAttribute(n);
    out.push([el.tagName.toLowerCase(), a('role') || '', text, a('aria-label') || '', a('data-qtip') || '',
              a('title') || '', a('placeholder') || '', a('name') || '', a('type') || '',
              keepClass(el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className),
              `${Math.round(r.x)},${Math.round(r.y)} ${Math.round(r.width)}x${Math.round(r.height)}`]);
    if (out.length >= max) break;
  }
  return out;
}
"""

CLEAN_HTML_JS = r"""
() => {
  const doc = document.documentElement.cloneNode(true);
  doc.querySelectorAll('script, style, noscript, link[rel=stylesheet]').forEach(e => e.remove());
  doc.querySelectorAll('input').forEach(e => {
    const t = (e.getAttribute('type') || '').toLowerCase();
    if (t === 'hidden' || t === 'password' || /token|viewstate|session|key/i.test(e.name || ''))
      e.setAttribute('value', '');
  });
  return '<!DOCTYPE html>\n' + doc.outerHTML;
}
"""

SECRET_VALUES_JS = r"""
() => [...document.querySelectorAll('input')].filter(e =>
  ['password', 'hidden'].includes((e.type || '').toLowerCase()) || /token|viewstate|session|key/i.test(e.name || ''))
  .map(e => e.value).filter(v => v && v.length >= 3)
"""

HEADER = "tag | role | text | aria-label | data-qtip | title | placeholder | name | type | classes | box"


def capture_paths(proof: Path) -> tuple[Path, Path]:
    stem = proof.with_suffix("")
    return stem.with_name(stem.name + "_page.txt"), stem.with_name(stem.name + "_page.html.gz")


def redact(text: str, secrets: list[str]) -> str:
    for value in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(value, "[redacted]")
    return text


async def _secrets(frame: Frame) -> list[str]:
    try:
        return await frame.evaluate(SECRET_VALUES_JS)
    except Exception:  # noqa: BLE001
        return []


async def _frame_text(frame: Frame, index: int) -> str:
    lines = [f"=== frame {index}: {frame.url or '(about:blank)'} " + ("(main)" if index == 0 else "")]
    try:
        aria = await frame.locator("body").aria_snapshot(timeout=5000)
        lines += ["--- ARIA snapshot (what get_by_role / get_by_label can see)",
                  aria[:ARIA_LIMIT] + ("\n... (truncated)" if len(aria) > ARIA_LIMIT else "")]
    except Exception as e:  # noqa: BLE001 - detached / cross-origin frame
        lines.append(f"--- ARIA snapshot unavailable: {type(e).__name__}")
    try:
        rows = await frame.evaluate(CONTROLS_JS, MAX_CONTROLS)
        lines += [f"--- visible controls ({len(rows)}{'+' if len(rows) >= MAX_CONTROLS else ''})", HEADER]
        lines += [" | ".join(str(c) for c in row) for row in rows]
    except Exception as e:  # noqa: BLE001
        lines.append(f"--- controls unavailable: {type(e).__name__}")
    return "\n".join(lines)


async def _frame_html(frame: Frame, index: int) -> str:
    try:
        html = await frame.evaluate(CLEAN_HTML_JS)
    except Exception as e:  # noqa: BLE001
        html = f"<!-- unavailable: {type(e).__name__} -->"
    return f"\n<!-- ===== frame {index}: {frame.url} ===== -->\n{html}"


async def _capture(page: Page, proof: Path, note: str, secrets: list[str]) -> Path:
    text_path, html_path = capture_paths(proof)
    frames = frames_of(page)
    secrets = [s for s in secrets if s and len(s) >= 3]
    for frame in frames:   # typed passwords show up in the ARIA snapshot as textbox values
        secrets += await _secrets(frame)
    texts = [await _frame_text(f, i) for i, f in enumerate(frames)]
    htmls = [await _frame_html(f, i) for i, f in enumerate(frames)]
    head = f"Page capture for {proof.name}\nPage URL: {page.url}\nStep message: {note}\nFrames: {len(frames)}\n"
    text_path.write_text(redact(head + "\n\n".join(texts) + "\n", secrets), encoding="utf-8")
    html_path.write_bytes(gzip.compress(redact("".join(htmls), secrets).encode("utf-8")))
    return text_path


async def save_screenshot(page: Optional[Page], path: Path, timeout_ms: int) -> Optional[Path]:
    """Full-page PNG proof; None when the page is gone (a crash must not hide the step result)."""
    if page is None:
        return None
    try:
        await page.screenshot(path=str(path), full_page=True, timeout=timeout_ms)
    except Exception as e:  # noqa: BLE001
        log.warning("screenshot failed for %s: %s", path.name, e)
        return None
    return path


async def capture_page(page: Optional[Page], proof: Optional[Path], note: str = "",
                       secrets: tuple[str, ...] = ()) -> Optional[Path]:
    """Save the page capture beside ``proof``; returns the readable ``_page.txt`` path or None.
    ``secrets`` (e.g. the run's password) and every password/hidden input value are redacted."""
    if page is None or proof is None:
        return None
    try:
        return await asyncio.wait_for(_capture(page, proof, note, list(secrets)), timeout=CAPTURE_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 - capture must never change the step result
        log.warning("page capture failed for %s: %s", proof.name, e)
        return None
