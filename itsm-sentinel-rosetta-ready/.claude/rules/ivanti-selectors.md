---
paths:
  - "app/runners/**"
  - "app/core/ivanti_api.py"
---

# Ivanti HEAT UI, REST API & Dynamic Scenario Rules

## Proven Ivanti REST API Behaviour (Reference: `rosetta/poc/ivanti_client.py` & `rosetta/FINDINGS.md`)
- **Dual Auth Modes:**
  - `api_key`: Send header `Authorization: rest_api_key=<key>`.
  - `session`: `POST <base_url>/api/rest/authentication/login` with JSON `{"tenant", "username", "password", "role"}` and set `Authorization` to the returned session string.
- **OData Base Path:** `<base_url>/api/odata/businessobject/<collection>` (where `<base_url>` includes `/HEAT` for on-premise or root tenant URL for cloud, stripped of trailing slash).
- **Empty Search = HTTP 204:** A `$filter` query matching 0 records returns `HTTP 204` with an empty body—treat as `[]`, not an error.
- **Missing Record = HTTP 400 `ISM_4000`:** Ivanti 2025.4 on-prem returns `HTTP 400` (`code: "ISM_4000"`, message containing `"cannot be found in the business object"` or `"Invalid key"`) instead of `404`. Handle both `404` and this exact `ISM_4000` payload as Not Found.
- **Paging Limit:** Never send `$top > 100` (`MAX_PAGE = 100`); use `$skip` + `$orderby=RecId` when paging.
- **Metadata Fallback:** `/api/odata/$metadata` returns `404 ISM_4004` when disabled; fall back to `$top=1` sample records or UI DOM inspection.
- **Guarded Creates & Safe Cleanup:** Never blindly retry a timed-out `POST`; search by unique marker/subject first to prevent duplicates. Tag automated test records (e.g., `[AUTO-TEST]` or `ivnt_LastImportSource`) and verify the marker client-side before deleting during cleanup.

## Dynamic Target URL & Login Handling
- Never hardcode a customer URL or tenant path. Accept `base_url` dynamically per run and normalize UI login entry points (e.g., `/Default.aspx` or root tenant URL).
- Detect role selection dynamically: read the role name from the sheet title, test step text (e.g., `"Self Service"`, `"Service Desk Analyst"`, `"Resolver"`), or active client profile, and select the matching role tile/dropdown if prompted after login.

## Selector Strategy
- Never match `id="ext-gen..."` or auto-generated Sencha/ExtJS class hashes.
- Prefer Playwright resilient locators: `page.get_by_role(...)`, `page.get_by_label(...)`, `page.locator("[data-qtip='...']")`, and `page.get_by_text(..., exact=True)`.
- Ivanti workspaces render inside nested iframes or tab panels; always scope locators to the active visible tab panel.

## Dynamic Service Request Form Algorithm
1. Load profile-specific overrides from `config/profiles/<profile>.json` (or default `config/sr_overrides.json`) keyed by Request Offering title -> field label -> value.
2. If Ivanti API credentials are configured, query `GET /api/odata/businessobject/ServiceReqTemplateParams?$filter=ParentLink_RecID eq '{RecId}'` (handling `204` empty responses) and compare field names against `artifacts/schema_snapshots/{host_slug}_{offering_slug}.json`. Emit `SCHEMA_DRIFT` if fields were added or removed, then update the snapshot.
3. Scan all currently visible form inputs inside the active Service Request panel:
   - Apply matching override value if present.
   - Otherwise, for mandatory fields (`*` indicator or `aria-required="true"`):
     - **Text / Textarea:** Fill `[AUTO-TEST] Automated UAT Input`.
     - **Dropdown / Picklist:** Click trigger, wait for async dropdown list, pick first non-empty valid option.
     - **Date Picker:** Fill tomorrow's date (`YYYY-MM-DD` or portal locale format).
     - **Checkbox / Radio:** Check/select first available option.
4. Wait `500ms` after each dropdown/checkbox change and re-scan visible inputs in case Ivanti conditionally reveals dependent fields.
5. Click **Review & Submit** (or **Submit**), capture full-page proof screenshot, and verify ticket creation + `Journal#Email` trigger.
