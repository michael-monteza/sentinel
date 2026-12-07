"""In-memory Ivanti OData server for httpx.MockTransport.

Reproduces the behaviours confirmed in rosetta/FINDINGS.md:
* $filter with no match -> 204, empty body
* $top > 100 -> 400 ISM_4000 "You cannot query more than 100 records"
* GET/PUT/DELETE of a missing RecId -> 400 ISM_4000 ("Invalid key" / "cannot be found ...")
* $metadata -> 404 ISM_4004
"""
from __future__ import annotations

import itertools
import json
import re
from typing import Any, Callable, Optional
from urllib.parse import unquote

import httpx

_FILTER_EQ = re.compile(r"^(\w+) eq '((?:[^']|'')*)'$")
_FILTER_SW = re.compile(r"^startswith\((\w+),'((?:[^']|'')*)'\)$")
_KEY = re.compile(r"/api/odata/businessobject/(\w+)\('([^']*)'\)$")
_COLL = re.compile(r"/api/odata/businessobject/(\w+)$")


def ism_4000(message: str) -> httpx.Response:
    return httpx.Response(400, json={"code": "ISM_4000", "description": "Bad Request",
                                     "message": [message]})


class FakeIvanti:
    def __init__(self, data: Optional[dict[str, list[dict]]] = None, loose_filter: bool = False):
        self.data = {k: list(v) for k, v in (data or {}).items()}
        self.calls: list[httpx.Request] = []
        self.loose_filter = loose_filter      # simulate a server filter that is "too loose"
        self.fail_next: list[Any] = []        # queued Responses or exceptions to return first
        self.hooks: dict[str, Callable[[httpx.Request], Optional[httpx.Response]]] = {}
        self._ids = itertools.count(1)
        self.session_token = "tenant#SESSION-123"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def requests(self, method: str) -> list[httpx.Request]:
        return [r for r in self.calls if r.method == method]

    # ------------------------------------------------------------------ dispatch
    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.fail_next:
            nxt = self.fail_next.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        path = unquote(request.url.path)
        for prefix, hook in self.hooks.items():
            if path.startswith(prefix):
                res = hook(request)
                if res is not None:
                    return res
        if path.endswith("/api/rest/authentication/login"):
            return httpx.Response(200, json=self.session_token)
        if path.endswith("$metadata"):
            return httpx.Response(404, json={"code": "ISM_4004", "message": ["Not found"]})
        if m := _KEY.search(path):
            return self._by_key(request, m.group(1), m.group(2))
        if m := _COLL.search(path):
            return self._collection(request, m.group(1))
        return httpx.Response(404)

    def _find(self, coll: str, rid: str) -> Optional[dict]:
        return next((r for r in self.data.get(coll, []) if r.get("RecId") == rid), None)

    def _by_key(self, request: httpx.Request, coll: str, rid: str) -> httpx.Response:
        rec = self._find(coll, rid)
        if request.method == "GET":
            return httpx.Response(200, json=rec) if rec else ism_4000("Invalid key")
        if rec is None:
            return ism_4000(f"Record '{rid}' cannot be found in the business object '{coll}'")
        if request.method == "PUT":
            rec.update(json.loads(request.content))
            return httpx.Response(200, json=rec)
        if request.method == "DELETE":
            self.data[coll].remove(rec)
            return httpx.Response(204)
        return httpx.Response(405)

    def _collection(self, request: httpx.Request, coll: str) -> httpx.Response:
        if request.method == "POST":
            rec = {**json.loads(request.content), "RecId": f"REC{next(self._ids):05d}"}
            self.data.setdefault(coll, []).append(rec)
            return httpx.Response(201, json=rec)
        q = request.url.params
        top = int(q.get("$top", "100"))
        if top > 100:
            return ism_4000("You cannot query more than 100 records")
        rows = [r for r in self.data.get(coll, []) if self._match(r, q.get("$filter"))]
        if q.get("$orderby") == "RecId":
            rows.sort(key=lambda r: r["RecId"])
        skip = int(q.get("$skip", "0"))
        rows = rows[skip:skip + top]
        if not rows:
            return httpx.Response(204)
        return httpx.Response(200, json={"@odata.context": "x", "value": rows})

    def _match(self, rec: dict, filt: Optional[str]) -> bool:
        if not filt or self.loose_filter:
            return True
        clauses = [c.strip() for c in filt.split(" and ")]
        for clause in clauses:
            if m := _FILTER_EQ.match(clause):
                if str(rec.get(m.group(1))) != m.group(2).replace("''", "'"):
                    return False
            elif m := _FILTER_SW.match(clause):
                if not str(rec.get(m.group(1)) or "").startswith(m.group(2).replace("''", "'")):
                    return False
            else:
                raise AssertionError(f"fake server cannot parse $filter: {clause!r}")
        return True
