"""Async Ivanti Neurons for ITSM REST/OData client (On-Prem HEAT and Cloud).

Port of ``rosetta/poc/ivanti_client.py``; quirks confirmed in ``rosetta/FINDINGS.md``:
search miss = HTTP 204 (-> []), missing RecId = HTTP 400 ISM_4000 (-> not found),
``$top`` capped at 100, ``$metadata`` 404 -> ``$top=1`` sample fallback, retries only on
timeout/connection/429/5xx and POST never re-sent blindly (``ivanti_ops.guarded_create``).
Template params, picklists, Journal#Email and cleanup live in ``app.core.ivanti_ops``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from typing import Any, Awaitable, Callable, Optional

import httpx

from app.core.ivanti_config import IvantiConfig
from app.core.ivanti_errors import (  # noqa: F401 (re-exported)
    IvantiAuthError, IvantiError, IvantiNotFound, IvantiRetryable, error_text, is_record_not_found,
    metadata_properties, odata_str,
)

log = logging.getLogger(__name__)

MAX_PAGE = 100
LOGIN_PATH = "/api/rest/authentication/login"


class IvantiClient:
    """Use as ``async with IvantiClient(cfg) as api: ...``."""

    def __init__(self, cfg: IvantiConfig, transport: Optional[httpx.AsyncBaseTransport] = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not cfg.has_credentials:
            raise IvantiAuthError("no API credentials configured; check cfg.has_credentials first")
        self.cfg = cfg
        self.sleep = sleep                       # injectable for tests
        self.stats: Counter = Counter()          # requests, retries, "HTTP <code>", "error:<type>"
        self.stats_seconds: Counter = Counter()  # wall time per HTTP method incl. retry waits
        self._session_token: Optional[str] = None
        if cfg.base_url.startswith("http://"):
            log.warning("Ivanti base URL uses plain HTTP: credentials are sent unencrypted (test/UAT only).")
        if not cfg.verify_tls:
            log.warning("TLS certificate verification is DISABLED for the Ivanti API client.")
        self.http = httpx.AsyncClient(
            base_url=cfg.base_url, verify=cfg.verify_tls, timeout=cfg.timeout,
            transport=transport, headers={"Accept": "application/json"},
        )

    async def __aenter__(self) -> "IvantiClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self.http.aclose()

    # ------------------------------------------------------------------ auth
    async def _auth_header(self) -> str:
        if self.cfg.auth_mode == "api_key":
            return f"rest_api_key={self.cfg.api_key}"
        if self._session_token is None:
            await self.login()
        return self._session_token or ""

    async def login(self) -> str:
        """Session mode: POST {base}/api/rest/authentication/login -> session string."""
        body = {"tenant": self.cfg.effective_tenant, "username": self.cfg.username,
                "password": self.cfg.password, "role": self.cfg.role}
        try:
            r = await self.http.post(LOGIN_PATH, json=body)
        except httpx.HTTPError as e:
            raise IvantiAuthError(f"login failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise IvantiAuthError(f"login failed: HTTP {r.status_code}")  # never echo the body/password
        try:
            token = r.json()
        except ValueError:
            token = r.text
        token = str(token).strip().strip('"')
        if not token:
            raise IvantiAuthError("login returned an empty session token")
        self._session_token = token
        return token

    # ------------------------------------------------------------------ http
    @staticmethod
    def is_retryable_status(code: int) -> bool:
        return code == 429 or 500 <= code <= 599

    def backoff_seconds(self, attempt: int, retry_after: Optional[str] = None) -> float:
        """attempt 0,1,2 -> base*1,2,4 (capped at 30s). A numeric Retry-After header wins (max 60s)."""
        if retry_after:
            try:
                return min(float(retry_after), 60.0)
            except ValueError:
                pass
        return min(self.cfg.backoff_base * (2 ** attempt), 30.0)

    async def request(self, method: str, path: str, params: Optional[dict] = None,
                      json_body: Any = None, accept: Optional[str] = None,
                      retry: bool = True) -> httpx.Response:
        """One OData call. retry=True: timeouts / connection errors / 429 / 5xx are retried with
        backoff (max cfg.max_retries). retry=False (POST): a retryable failure raises IvantiRetryable."""
        url = f"/api/odata/{path.lstrip('/')}"
        attempts = 1 + (self.cfg.max_retries if retry else 0)
        relogged = False
        t0 = time.perf_counter()
        try:
            attempt = 0
            while attempt < attempts:
                self.stats["requests"] += 1
                headers = {"Authorization": await self._auth_header()}
                if accept:
                    headers["Accept"] = accept
                try:
                    r = await self.http.request(method, url, params=params, json=json_body, headers=headers)
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    self.stats[f"error:{type(e).__name__}"] += 1
                    if attempt + 1 < attempts:
                        await self._backoff(method, url, attempt, attempts, type(e).__name__)
                        attempt += 1
                        continue
                    raise IvantiRetryable(f"{method} {url} failed: {type(e).__name__}") from None
                self.stats[f"HTTP {r.status_code}"] += 1
                log.info("%s %s -> HTTP %s (%d bytes)", method, url, r.status_code, len(r.content))
                if r.status_code == 401 and self.cfg.auth_mode == "session" and not relogged:
                    self._session_token, relogged = None, True  # session expired: log in once more
                    continue
                if self.is_retryable_status(r.status_code):
                    if attempt + 1 < attempts:
                        await self._backoff(method, url, attempt, attempts, f"HTTP {r.status_code}",
                                            r.headers.get("Retry-After"))
                        attempt += 1
                        continue
                    if not retry:
                        raise IvantiRetryable(f"{method} {url}: {error_text(r)}")
                return r
        finally:
            self.stats_seconds[method] += time.perf_counter() - t0
        raise IvantiError("unreachable")  # pragma: no cover

    async def _backoff(self, method: str, url: str, attempt: int, attempts: int, why: str,
                       retry_after: Optional[str] = None) -> None:
        wait = self.backoff_seconds(attempt, retry_after)
        self.stats["retries"] += 1
        log.warning("%s %s %s - retry %d/%d in %.1fs", method, url, why, attempt + 1, attempts - 1, wait)
        await self.sleep(wait)

    # ------------------------------------------------------------------ reads
    async def query(self, collection: str, filter_: Optional[str] = None, select: Optional[str] = None,
                    top: Optional[int] = None, skip: Optional[int] = None,
                    orderby: Optional[str] = None) -> list[dict]:
        """GET businessobject/<collection> with OData options. HTTP 204 -> []. $top capped at 100."""
        params: dict[str, str] = {}
        if filter_:
            params["$filter"] = filter_
        if select:
            params["$select"] = select
        params["$top"] = str(max(1, min(top or MAX_PAGE, MAX_PAGE)))
        if skip:
            params["$skip"] = str(skip)
        if orderby:
            params["$orderby"] = orderby
        r = await self.request("GET", f"businessobject/{collection}", params)
        if r.status_code == 204 or not r.content:
            return []
        if r.status_code != 200:
            raise IvantiError(f"query {collection}: {error_text(r)}")
        body = r.json()
        if isinstance(body, list):
            return body
        return body.get("value", [body]) if isinstance(body, dict) else []

    async def search(self, collection: str, field: str, value: object, select: str = "RecId",
                     top: Optional[int] = None, skip: Optional[int] = None,
                     orderby: Optional[str] = None) -> list[dict]:
        """``<field> eq '<value>'`` search; no match (HTTP 204) -> []."""
        return await self.query(collection, f"{field} eq {odata_str(value)}", select, top, skip, orderby)

    async def query_all(self, collection: str, filter_: Optional[str] = None,
                        select: Optional[str] = None, max_records: int = 2000) -> list[dict]:
        """Page through results with $top=100 + $skip + $orderby=RecId (deduplicated by RecId)."""
        out: list[dict] = []
        seen: set[str] = set()
        skip = 0
        while len(out) <= max_records:
            page = await self.query(collection, filter_, select, MAX_PAGE, skip or None, "RecId")
            new = [r for r in page if r.get("RecId") not in seen]
            seen.update(str(r.get("RecId")) for r in new)
            out.extend(new)
            if len(page) < MAX_PAGE or not new:
                break
            skip += MAX_PAGE
        return out

    async def get_by_recid(self, collection: str, recid: str) -> Optional[dict]:
        r = await self.request("GET", f"businessobject/{collection}({odata_str(recid)})")
        if r.status_code == 204 or is_record_not_found(r):
            return None
        if r.status_code != 200:
            raise IvantiError(f"get {collection} {recid}: {error_text(r)}")
        return r.json()

    # ------------------------------------------------------------------ writes
    async def create(self, collection: str, fields: dict) -> dict:
        """POST without blind retry: re-sending after a timeout could duplicate the record."""
        r = await self.request("POST", f"businessobject/{collection}", json_body=fields, retry=False)
        if r.status_code not in (200, 201):
            raise IvantiError(f"create {collection}: {error_text(r)}")
        body = r.json() if r.content else {}
        if not body.get("RecId"):
            raise IvantiError(f"create {collection}: HTTP {r.status_code} but no RecId in response")
        return body

    async def update(self, collection: str, recid: str, fields: dict) -> dict:
        r = await self.request("PUT", f"businessobject/{collection}({odata_str(recid)})", json_body=fields)
        if is_record_not_found(r):
            raise IvantiNotFound(f"update {collection}: RecId {recid} not found (deleted?)")
        if r.status_code not in (200, 204):
            raise IvantiError(f"update {collection} {recid}: {error_text(r)}")
        return r.json() if r.content else {}

    async def delete(self, collection: str, recid: str) -> bool:
        """True = deleted, False = already gone. Safe to retry (idempotent)."""
        r = await self.request("DELETE", f"businessobject/{collection}({odata_str(recid)})")
        if r.status_code in (200, 202, 204):
            return True
        if is_record_not_found(r):
            return False
        raise IvantiError(f"delete {collection} {recid}: {error_text(r)}")

    # ------------------------------------------------------------------ schema
    async def describe_fields(self, collection: str) -> tuple[str, list[str]]:
        """Field names for a collection: $metadata when available, else a $top=1 sample record.
        Returns (source, names); source is 'metadata', 'sample' or 'empty'."""
        for path in ("businessobject/$metadata", "$metadata"):
            r = await self.request("GET", path, accept="application/xml")
            if r.status_code == 200 and "<" in r.text[:200]:
                return "metadata", metadata_properties(r.text, collection)
        sample = await self.query(collection, top=1)
        if not sample:
            return "empty", []
        return "sample", sorted(k for k in sample[0] if not k.startswith("@"))
