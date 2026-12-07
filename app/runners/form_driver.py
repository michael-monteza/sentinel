"""Field discovery and manipulation for dynamic Ivanti forms.

``FormDriver`` is the narrow interface the dynamic filler needs; the Playwright
implementation scans the DOM with one script (labels from ``<label>``,
``aria-label``/``aria-labelledby``, ExtJS field containers, ``data-qtip`` or
placeholder) and tags each field with a ``data-sentinel-field`` attribute so it
can be re-located without relying on generated ExtJS ids.
"""
from __future__ import annotations

import re
from typing import Literal, Optional, Protocol

from playwright.async_api import Locator, Page
from pydantic import BaseModel

from app.runners.heat_lookup import fill_lookup
from app.runners.heat_ui import choose_in_list
from app.runners.ui_helpers import frames_of

FieldType = Literal["text", "textarea", "number", "combo", "lookup", "date", "checkbox", "radio"]


class FieldInfo(BaseModel):
    key: str                    # driver handle (data-sentinel-field value)
    label: str
    type: FieldType
    required: bool = False
    value: str = ""
    options: list[str] = []     # native <select> options / radio group values
    placeholder: str = ""

    @property
    def is_choice(self) -> bool:
        return self.type in ("combo", "lookup", "checkbox", "radio")


class FormDriver(Protocol):
    async def scan(self) -> list[FieldInfo]: ...
    async def fill(self, field: FieldInfo, value: str) -> None: ...
    async def choose(self, field: FieldInfo, value: Optional[str]) -> str: ...
    async def lookup(self, field: FieldInfo, value: Optional[str]) -> str: ...
    async def check(self, field: FieldInfo, value: Optional[str] = None) -> str: ...
    async def wait(self, ms: int) -> None: ...


SCAN_JS = r"""
(root) => {
  const visible = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const clean = (t) => (t || '').replace(/\s+/g, ' ').replace(/[*:]+\s*$/, '').trim();
  const labelOf = (el) => {
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    if (ids.length) return ids.map(i => (document.getElementById(i) || {}).textContent || '').join(' ');
    if (el.id) { const l = root.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return l.textContent; }
    const wrap = el.closest('label'); if (wrap) return wrap.textContent;
    const item = el.closest('.x-form-item, .x-field, .form-group, [data-field]');
    if (item) { const l = item.querySelector('label, .x-form-item-label'); if (l) return l.textContent; }
    return el.getAttribute('data-qtip') || el.getAttribute('placeholder') || el.getAttribute('frsqa_fname') ||
           (/^ext-/.test(el.getAttribute('name') || '') ? '' : el.getAttribute('name')) || '';
  };   // ext-comp-NNNN names change on every page load: never a label
  const rawLabel = (el) => {
    const item = el.closest('.x-form-item, .x-field, .form-group, [data-field]');
    const l = (el.id && root.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || (item && item.querySelector('label, .x-form-item-label'));
    return (l && l.textContent) || el.getAttribute('aria-label') || '';
  };
  const typeOf = (el) => {
    const t = (el.getAttribute('type') || '').toLowerCase(), role = el.getAttribute('role') || '';
    if (el.tagName === 'SELECT' || role === 'combobox' || el.getAttribute('aria-haspopup') === 'listbox') return 'combo';
    if (t === 'checkbox' || role === 'checkbox') return 'checkbox';
    if (t === 'radio' || role === 'radio') return 'radio';
    if (el.tagName === 'TEXTAREA') return 'textarea';
    if (t === 'date' || el.closest('.x-form-type-date, .x-field-date')) return 'date';
    if (/(yyyy|dd\/mm|mm\/dd)/i.test(el.getAttribute('placeholder') || '')) return 'date';
    if (t === 'number') return 'number';
    const item = el.closest('.x-form-item, .x-field');
    if (item && item.querySelector('.x-form-trigger, .x-form-arrow-trigger')) return 'combo';
    const wrap = el.closest('.x-form-field-trigger-wrap');   // HEAT: dropdown arrow or lookup magnifier
    if (wrap && [...wrap.querySelectorAll('.x-form-arrow-trigger')].some(visible)) return 'combo';
    if (wrap && [...wrap.querySelectorAll('.x-icon-magnifier')].some(visible)) return 'lookup';
    return 'text';
  };
  const heatRequired = (el) => {   // HEAT puts the * in a sibling cell of the same row
    const cell = el.closest('td.x-frs-form-item-cell'); const tr = cell && cell.parentElement;
    return !!(tr && tr.querySelector('.x-frs-required-icon, .x-frs-invalid-icon'));
  };
  const els = root.querySelectorAll('input, textarea, select, [role=combobox], [role=checkbox], [role=radio]');
  const out = []; const radios = new Set(); let n = 0;
  for (const el of els) {
    const t = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'file', 'image'].includes(t)) continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || !visible(el)) continue;
    const type = typeOf(el);
    if (type === 'radio' && el.name) { if (radios.has(el.name)) continue; radios.add(el.name); }
    const key = el.getAttribute('data-sentinel-field') || `f${Date.now().toString(36)}_${n++}`;
    el.setAttribute('data-sentinel-field', key);
    const raw = rawLabel(el);
    const item = el.closest('.x-form-item, .x-field');
    const required = el.required || el.getAttribute('aria-required') === 'true' || /\*/.test(raw) ||
      !!(item && item.querySelector('.x-form-required, .required')) || heatRequired(el);
    let options = [];
    if (el.tagName === 'SELECT') options = [...el.options].map(o => o.text.trim());
    if (type === 'radio' && el.name) options = [...root.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)].map(r => clean(labelOf(r)));
    const value = (type === 'checkbox') ? String(el.checked || el.getAttribute('aria-checked') === 'true') : (el.value || '');
    out.push({ key, label: clean(type === 'radio' && el.name ? (rawLabel(el) || el.name) : labelOf(el)),
               type, required, value, options, placeholder: el.getAttribute('placeholder') || '' });
  }
  return out;
}
"""

LISTBOX_OPTIONS = ("[role='listbox']:visible [role='option'], .x-boundlist:visible .x-boundlist-item, "
                   "ul[role='listbox']:visible li, .x-combo-list:visible .x-combo-list-item")


class PlaywrightFormDriver:
    """Operates on the active Service Request / record form panel."""

    def __init__(self, page: Page, scope: Optional[Locator] = None, option_timeout_ms: int = 5000):
        self.page = page
        self.scope = scope or page.locator("body")
        self.option_timeout_ms = option_timeout_ms

    def _loc(self, field: FieldInfo) -> Locator:
        return self.scope.locator(f"[data-sentinel-field='{field.key}']")

    async def scan(self) -> list[FieldInfo]:
        raw = await self.scope.evaluate(SCAN_JS)
        return [FieldInfo(**f) for f in raw]

    async def fill(self, field: FieldInfo, value: str) -> None:
        loc = self._loc(field)
        await loc.fill(value)
        await loc.press("Tab")

    async def choose(self, field: FieldInfo, value: Optional[str]) -> str:
        loc = self._loc(field)
        if await loc.evaluate("e => e.tagName") == "SELECT":
            options = [o for o in field.options if o.strip()]
            pick = value if value is not None else (options[0] if options else "")
            if not pick:
                raise LookupError(f"combo {field.label!r} has no options")
            await loc.select_option(label=pick)
            return pick
        if value:   # HEAT: typing (fill) does not open the list; ArrowDown on an empty field does
            return await choose_in_list(self.page, loc, (value,), self.option_timeout_ms)
        await loc.click()
        if value is not None:
            await loc.fill(value)
        else:
            await loc.press("ArrowDown")      # ExtJS combos open their full list on ArrowDown
        # ExtJS draws the list lazily, in the form's own frame (HEAT) or the main page
        items = await self._wait_options()
        texts = [t.strip() for t in await items.all_inner_texts()]
        if value is not None:
            pattern = re.compile(rf"^\s*{re.escape(value)}\s*$", re.I)
            idx = next((i for i, t in enumerate(texts) if pattern.match(t)), None)
        else:
            idx = next((i for i, t in enumerate(texts) if t), None)
        if idx is None:
            raise LookupError(f"no option {value or '(non-empty)'!r} for combo {field.label!r}")
        await items.nth(idx).click()
        return texts[idx]

    async def _wait_options(self) -> Locator:
        """Visible list options in the form's frame or the main page (locators of two frames
        cannot be combined with ``or_``, so poll both)."""
        waited = 0
        while True:
            for items in [self.scope.locator(LISTBOX_OPTIONS)] + [f.locator(LISTBOX_OPTIONS) for f in frames_of(self.page)]:
                if await items.count() and await items.first.is_visible():
                    return items
            if waited >= self.option_timeout_ms:
                raise LookupError("dropdown list did not open")
            await self.page.wait_for_timeout(200)
            waited += 200

    async def lookup(self, field: FieldInfo, value: Optional[str]) -> str:
        """HEAT lookup (magnifier): type + leave, answering the search window it may open."""
        return await fill_lookup(self.page, self._loc(field), value)

    async def check(self, field: FieldInfo, value: Optional[str] = None) -> str:
        loc = self._loc(field)
        if field.type == "radio" and value:
            await self.scope.get_by_label(re.compile(rf"^\s*{re.escape(value)}\s*$", re.I)).first.check()
            return value
        if field.type == "checkbox" and str(value).lower() in ("false", "unchecked", "no", "0"):
            await loc.set_checked(False)
            return "unchecked"
        await loc.check()
        return value or (field.options[0] if field.options else "checked")

    async def wait(self, ms: int) -> None:
        await self.page.wait_for_timeout(ms)
