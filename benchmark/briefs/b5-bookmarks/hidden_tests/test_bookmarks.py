"""Hidden acceptance tests for brief b5 (bookmarks). Never shown to ARK's models."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator

import pytest

ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


@pytest.fixture
def base() -> Iterator[str]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "bookmarks", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=ENV,
    )  # fmt: skip
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line.startswith("listening on http://127.0.0.1:"), line
        yield line.removeprefix("listening on ")
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def call(
    base: str, method: str, path: str, body: object = None, raw: bytes | None = None
) -> tuple[int, dict[str, str], object]:
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            text = resp.read().decode()
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, json.loads(text) if text else None
    except urllib.error.HTTPError as err:
        text = err.read().decode()
        return err.code, {k.lower(): v for k, v in err.headers.items()}, json.loads(text) if text else None


def test_create_list_get_and_delete(base: str) -> None:
    status, _, made = call(base, "POST", "/bookmarks", {"url": "https://a.example", "title": " A ", "tags": ["Py", "web", "py"]})
    assert status == 201 and made == {"id": 1, "url": "https://a.example", "title": "A", "tags": ["py", "web"]}
    call(base, "POST", "/bookmarks", {"url": "http://b.example", "title": "B"})
    status, _, items = call(base, "GET", "/bookmarks")
    assert status == 200 and [b["id"] for b in items] == [1, 2]  # type: ignore[index, union-attr]
    assert call(base, "GET", "/bookmarks/2")[2] == {"id": 2, "url": "http://b.example", "title": "B", "tags": []}
    status, headers, body = call(base, "DELETE", "/bookmarks/1")
    assert status == 204 and body is None
    assert call(base, "GET", "/bookmarks/1")[:1] == (404,)
    assert call(base, "DELETE", "/bookmarks/1")[0] == 404


def test_tags_filter_case_insensitively(base: str) -> None:
    call(base, "POST", "/bookmarks", {"url": "https://a.example", "title": "A", "tags": ["Python"]})
    call(base, "POST", "/bookmarks", {"url": "https://b.example", "title": "B", "tags": ["rust"]})
    status, _, items = call(base, "GET", "/bookmarks?tag=PYTHON")
    assert status == 200 and [b["url"] for b in items] == ["https://a.example"]  # type: ignore[index, union-attr]


def test_rules_give_400_and_duplicates_409(base: str) -> None:
    for bad in (
        {"url": "ftp://a.example", "title": "A"},
        {"url": "https://a.example", "title": "  "},
        {"url": "https://a.example", "title": "x" * 201},
        {"url": "https://a.example", "title": "A", "tags": "web"},
        ["not", "an", "object"],
    ):
        status, _, body = call(base, "POST", "/bookmarks", bad)
        assert status == 400 and isinstance(body, dict) and "error" in body, bad
    assert call(base, "POST", "/bookmarks", {"url": "https://a.example", "title": "A"})[0] == 201
    assert call(base, "POST", "/bookmarks", {"url": "https://a.example", "title": "Again"})[2] == {"error": "duplicate url"}


def test_malformed_and_oversized_bodies(base: str) -> None:
    status, _, body = call(base, "POST", "/bookmarks", raw=b"{not json")
    assert status == 400 and "Traceback" not in json.dumps(body)
    status, _, body = call(base, "POST", "/bookmarks", raw=b'{"url": "' + b"a" * (1024 * 1024 + 10) + b'"}')
    assert status == 413 and body == {"error": "too large"}


def test_unknown_paths_and_every_answer_sends_nosniff(base: str) -> None:
    for method, path in (("GET", "/nope"), ("GET", "/bookmarks"), ("POST", "/nope"), ("DELETE", "/bookmarks/9")):
        status, headers, _ = call(base, method, path, {} if method == "POST" else None)
        assert headers.get("x-content-type-options") == "nosniff", (method, path)
        if path != "/bookmarks":
            assert status == 404
    assert call(base, "GET", "/bookmarks")[1]["content-type"].startswith("application/json")
