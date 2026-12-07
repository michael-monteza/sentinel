---
paths:
  - "app/runners/**"
  - "app/core/ivanti_api.py"
---

# Ivanti HEAT UI & Dynamic Form Rules

## Selector Strategy
- Never match `id="ext-gen..."` or auto-generated Sencha/ExtJS class hashes.
- Prefer Playwright resilient locators: `page.get_by_role(...)`, `page.get_by_label(...)`, `page.locator("[data-qtip='...']")`, and `page.get_by_text(..., exact=True)`.
- Ivanti workspaces render inside nested iframes or tab panels; always scope locators to the active visible tab panel.

## Dynamic Service Request Form Algorithm
1. Load `config/sr_overrides.json` keyed by Request Offering title -> field label -> value.
2. If Ivanti API key is configured, query `GET /api/odata/businessobject/ServiceReqTemplateParams?$filter=ParentLink_RecID eq '{RecId}'` and compare field names against `artifacts/schema_snapshots/{offering_slug}.json`. Emit `SCHEMA_DRIFT` if fields were added or removed, then update the snapshot.
3. Scan all currently visible form inputs inside the active Service Request panel:
   - Apply matching value from `sr_overrides.json` if present.
   - Otherwise, for mandatory fields (`*` indicator or `aria-required="true"`):
     - **Text / Textarea:** Fill `[AUTO-TEST] Automated UAT Input`.
     - **Dropdown / Picklist:** Click trigger, wait for async dropdown list, pick first non-empty valid option.
     - **Date Picker:** Fill tomorrow's date (`YYYY-MM-DD` or portal locale format).
     - **Checkbox / Radio:** Check/select first available option.
4. Wait `500ms` after each dropdown/checkbox change and re-scan visible inputs in case Ivanti conditionally reveals dependent fields.
5. Click **Review & Submit** (or **Submit**), capture full-page proof screenshot, and verify ticket creation + `Journal#Email` trigger.
