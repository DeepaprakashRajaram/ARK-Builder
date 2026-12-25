"""The bookmarks API on the standard library's HTTP server."""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 1024 * 1024
_ITEM = re.compile(r"^/bookmarks/(\d+)$")


class Store:
    def __init__(self) -> None:
        self.items: dict[int, dict[str, object]] = {}
        self.next_id = 1
        self.lock = threading.Lock()

    def add(self, data: object) -> tuple[int, dict[str, object]]:
        if not isinstance(data, dict):
            return 400, {"error": "the body must be a JSON object"}
        url, title, tags = data.get("url"), data.get("title"), data.get("tags", [])
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return 400, {"error": "url must start with http:// or https://"}
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
            return 400, {"error": "title must be 1 to 200 characters"}
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            return 400, {"error": "tags must be a list of strings"}
        with self.lock:
            if any(b["url"] == url for b in self.items.values()):
                return 409, {"error": "duplicate url"}
            item: dict[str, object] = {
                "id": self.next_id,
                "url": url,
                "title": title.strip(),
                "tags": sorted({t.lower() for t in tags}),
            }
            self.items[self.next_id] = item
            self.next_id += 1
            return 201, item


def _tags(item: dict[str, object]) -> list[str]:
    tags = item["tags"]
    return [str(t) for t in tags] if isinstance(tags, list) else []


def make_handler(store: Store) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def send(self, status: int, body: object | None) -> None:
            data = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("X-Content-Type-Options", "nosniff")
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            if parts.path == "/bookmarks":
                tag = parse_qs(parts.query).get("tag", [None])[0]
                items = [store.items[k] for k in sorted(store.items)]
                if tag is not None:
                    items = [b for b in items if tag.lower() in _tags(b)]
                self.send(200, items)
                return
            m = _ITEM.match(parts.path)
            if m and int(m.group(1)) in store.items:
                self.send(200, store.items[int(m.group(1))])
                return
            self.send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if urlsplit(self.path).path != "/bookmarks":
                self.send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                if length <= 16 * MAX_BODY:  # read and drop it, so the client sees the answer
                    remaining = length
                    while remaining > 0:
                        remaining -= len(self.rfile.read(min(remaining, 65536)) or b"x" * remaining)
                self.send(413, {"error": "too large"})
                self.close_connection = True
                return
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self.send(400, {"error": "the body is not JSON"})
                return
            status, body = store.add(data)
            self.send(status, body)

        def do_DELETE(self) -> None:
            m = _ITEM.match(urlsplit(self.path).path)
            if m and store.items.pop(int(m.group(1)), None) is not None:
                self.send(204, None)
                return
            self.send(404, {"error": "not found"})

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bookmarks")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(Store()))
    print(f"listening on http://127.0.0.1:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0
