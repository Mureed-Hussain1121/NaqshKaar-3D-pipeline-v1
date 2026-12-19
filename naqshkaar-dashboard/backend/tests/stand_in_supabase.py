"""A stand-in Supabase on this computer, to rehearse publishing without touching the real project:

    python tests/stand_in_supabase.py FOLDER [--port 54321]

then, in another window, start the dashboard with
    SUPABASE_URL=http://127.0.0.1:54321   SUPABASE_SERVICE_KEY=service-role-test-key

Uploads land in FOLDER/files and the table in FOLDER/rows.json, with every column of contract v1. It answers only this
computer. Because its address is 127.0.0.1, models of the mock engine may be published to it, and only to it.
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

from fake_supabase import KEY, FakeSupabase

COLUMNS = ("source_product_id", "line_id", "variant_label", "in_stock", "dimension_source", "dimension_confidence",
           "components")  # fmt: skip


def serve(folder: Path, port: int) -> None:
    fake = FakeSupabase()
    table = folder / "rows.json"
    (folder / "files").mkdir(parents=True, exist_ok=True)
    if table.is_file():
        fake.rows = json.loads(table.read_text(encoding="utf-8"))
    else:  # one row, so the dashboard can see which columns there are
        fake.rows = [{"id": "row-entered-by-hand", "name": "Entered by hand", "product_url": "https://example.test/",
                      "is_active": False, **dict.fromkeys(COLUMNS)}]  # fmt: skip

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            request = httpx.Request(self.command, f"http://127.0.0.1:{port}{self.path}", headers=dict(self.headers), content=body)
            response = fake(request)
            for name, (data, _) in fake.files.items():
                target = (folder / "files" / name).resolve()
                if (folder / "files").resolve() in target.parents:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
            table.write_text(json.dumps(fake.rows, indent=1, ensure_ascii=False), encoding="utf-8")
            self.send_response(response.status_code)
            self.send_header("content-type", response.headers.get("content-type", "application/json"))
            self.send_header("content-length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = do_PATCH = do_DELETE = answer

    print(f"SUPABASE_URL=http://127.0.0.1:{port}  SUPABASE_SERVICE_KEY={KEY}  folder {folder}", flush=True)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--port", type=int, default=54321)
    options = parser.parse_args()
    serve(options.folder, options.port)
