"""A small client for the two Supabase services the publisher uses: Storage and the REST API.

Uses the SERVICE-ROLE key (server side only: it bypasses Row Level Security). Never send it to a
browser, never commit it.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from naqshkaar_dashboard.config import get_settings


class SupabaseError(Exception):
    """Supabase refused or could not be reached. The message says which and why."""


class Supabase:
    def __init__(self, url: str, key: str, bucket: str, table: str, transport: httpx.BaseTransport | None = None):
        self.url, self.key, self.bucket, self.table = url.rstrip("/"), key, bucket, table
        self._http = httpx.Client(
            headers={"apikey": key, "Authorization": f"Bearer {key}"},
            timeout=120,
            transport=transport,
        )

    @classmethod
    def from_settings(cls, transport: httpx.BaseTransport | None = None) -> Supabase:
        s = get_settings()
        return cls(s.supabase_url, s.supabase_service_key, s.supabase_bucket, s.supabase_table, transport)

    @property
    def configured(self) -> bool:
        return bool(self.url and self.key)

    def close(self) -> None:
        self._http.close()

    def _check(self, response: httpx.Response, what: str) -> httpx.Response:
        if response.status_code >= 400:
            detail = response.text[:300]
            raise SupabaseError(f"{what}: HTTP {response.status_code} {detail}")
        return response

    def _request(self, method: str, path: str, what: str, **kw: Any) -> httpx.Response:
        try:
            return self._check(self._http.request(method, f"{self.url}{path}", **kw), what)
        except httpx.HTTPError as exc:
            raise SupabaseError(f"{what}: Supabase cannot be reached ({exc})") from exc

    # ---- Storage
    def public_url(self, path: str) -> str:
        return f"{self.url}/storage/v1/object/public/{self.bucket}/{quote(path)}"

    def upload(self, path: str, data: bytes, content_type: str) -> None:
        self._request(
            "POST", f"/storage/v1/object/{self.bucket}/{quote(path)}", f"upload {path}",
            content=data, headers={"Content-Type": content_type, "x-upsert": "true",
                                   "Cache-Control": "max-age=31536000"},
        )  # fmt: skip

    def delete(self, paths: list[str]) -> None:
        if paths:
            self._request("DELETE", f"/storage/v1/object/{self.bucket}", "delete files", json={"prefixes": paths})

    # ---- the products table
    def find_by_product_url(self, product_url: str) -> dict | None:
        rows = self._request(
            "GET", f"/rest/v1/{self.table}", "look up the product",
            params={"product_url": f"eq.{product_url}", "select": "*"},
        ).json()  # fmt: skip
        return rows[0] if rows else None

    def find_by_id(self, row_id: str) -> dict | None:
        rows = self._request(
            "GET", f"/rest/v1/{self.table}", "look up the row", params={"id": f"eq.{row_id}", "select": "*"}
        ).json()
        return rows[0] if rows else None

    def insert(self, row: dict) -> dict:
        rows = self._request(
            "POST", f"/rest/v1/{self.table}", "add the product row",
            json=row, headers={"Prefer": "return=representation"},
        ).json()  # fmt: skip
        return rows[0]

    def update(self, row_id: str, values: dict) -> dict:
        rows = self._request(
            "PATCH", f"/rest/v1/{self.table}", "update the product row",
            params={"id": f"eq.{row_id}"}, json=values, headers={"Prefer": "return=representation"},
        ).json()  # fmt: skip
        if not rows:
            raise SupabaseError(f"update the product row: row {row_id} no longer exists in Supabase")
        return rows[0]

    def delete_row(self, row_id: str) -> None:
        """Nothing to delete is fine: that is what was wanted."""
        self._request("DELETE", f"/rest/v1/{self.table}", "delete the product row", params={"id": f"eq.{row_id}"})

    def all_rows(self) -> list[dict]:
        rows: list[dict] = []
        while True:
            page = self._request(
                "GET", f"/rest/v1/{self.table}", "read the products",
                params={"select": "*", "order": "id", "limit": "500", "offset": str(len(rows))},
            ).json()  # fmt: skip
            rows += page
            if len(page) < 500:
                return rows

    def sample_row(self) -> dict | None:
        rows = self._request("GET", f"/rest/v1/{self.table}", "read a row", params={"select": "*", "limit": "1"}).json()
        return rows[0] if rows else None
