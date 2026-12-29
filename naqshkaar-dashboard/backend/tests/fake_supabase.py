"""An in-memory stand-in for Supabase Storage and the REST API (PostgREST), enough for the publisher."""

from __future__ import annotations

import json
import uuid
from urllib.parse import unquote

import httpx

KEY = "service-role-test-key"


class FakeSupabase:
    def __init__(self, bucket: str = "naqshkaar-products"):
        self.bucket = bucket
        self.files: dict[str, tuple[bytes, str]] = {}
        self.rows: list[dict] = []
        self.fail_writes = False
        self.calls: list[str] = []
        self.break_at: int | None = None  # the number of the request (from now) at which the connection breaks
        self.answer_lost = False  # it breaks after the request was carried out: only the answer is lost

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        self.calls.append(f"{request.method} {path}")
        if self.break_at is not None:
            self.break_at -= 1
            if self.break_at < 0:
                if self.break_at == -1 and self.answer_lost:
                    self._answer(request, path)
                raise httpx.ConnectError("the connection broke", request=request)
        return self._answer(request, path)

    def _answer(self, request: httpx.Request, path: str) -> httpx.Response:
        if request.headers.get("apikey") != KEY or request.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(401, json={"message": "Invalid API key"})
        object_prefix = f"/storage/v1/object/{self.bucket}"
        if path.startswith(object_prefix + "/") and request.method == "POST":
            self.files[path[len(object_prefix) + 1 :]] = (request.content, request.headers["content-type"])
            return httpx.Response(200, json={"Key": path})
        if path == object_prefix and request.method == "DELETE":
            for name in json.loads(request.content)["prefixes"]:
                self.files.pop(name, None)
            return httpx.Response(200, json=[])
        if path == "/rest/v1/products":
            return self._rest(request)
        return httpx.Response(404, json={"message": f"no route {path}"})

    def _rest(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if request.method == "GET":
            rows = self.rows
            if "product_url" in params:
                rows = [r for r in rows if r["product_url"] == params["product_url"].removeprefix("eq.")]
            if "id" in params:
                rows = [r for r in rows if r["id"] == params["id"].removeprefix("eq.")]
            if "limit" in params:
                rows = rows[: int(params["limit"])]
            return httpx.Response(200, json=rows)
        if request.method == "DELETE":
            self.rows = [r for r in self.rows if r["id"] != params["id"].removeprefix("eq.")]
            return httpx.Response(204)
        if self.fail_writes:
            return httpx.Response(500, json={"message": "database is down"})
        body = json.loads(request.content)
        if request.method == "POST":
            row = {"id": str(uuid.uuid4()), "created_at": "2026-12-13T00:00:00+00:00", **body}
            self.rows.append(row)
            return httpx.Response(201, json=[row])
        if request.method == "PATCH":
            wanted = params["id"].removeprefix("eq.")
            matched = [r for r in self.rows if r["id"] == wanted]
            for row in matched:
                row.update(body)
            return httpx.Response(200, json=matched)
        return httpx.Response(405)
