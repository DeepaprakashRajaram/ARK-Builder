"""Real `sbx` sandbox test for B5a: a test can serve and call HTTP on loopback, offline.

An API's acceptance tests start the project's server on 127.0.0.1 with port 0
and call it over real HTTP. The sandbox has no network, so this checks that
loopback still works there, for both packs, through `verify_commit` exactly as
the build runs it. Excluded from the default `tools/check.py` suite; run with
`-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.verifier import verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"

pytestmark = pytest.mark.sandbox

PY_SERVER = b'''"""A tiny JSON API on the standard library."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def make_server(port: int = 0) -> ThreadingHTTPServer:
    """A server on 127.0.0.1; port 0 lets the system pick a free port."""
    return ThreadingHTTPServer(("127.0.0.1", port), _Handler)


def hello() -> str:
    return "ok"


__all__ = ["hello", "make_server"]
'''

PY_TEST = b'''"""The API answers over real HTTP on loopback."""

from __future__ import annotations

import json
import threading
import urllib.request

from app import make_server


def test_api_answers_over_http() -> None:
    server = make_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read()) == {"ok": True}
    finally:
        server.shutdown()
        server.server_close()
'''

TS_SERVER = b"""import { createServer, type Server } from "node:http";

export function makeServer(): Server {
  return createServer((_req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
}

export function hello(): string {
  return "ok";
}
"""

TS_TEST = b"""import assert from "node:assert/strict";
import type { AddressInfo } from "node:net";
import { test } from "node:test";
import { makeServer } from "../src/app/index.ts";

test("smoke_hello", async () => {
  const server = makeServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const { port } = server.address() as AddressInfo;
    const res = await fetch(`http://127.0.0.1:${port}/`);
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { ok: true });
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
});
"""


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


@pytest.mark.parametrize(
    ("pack_id", "files", "expected"),
    [
        (
            "python",
            {"src/app/__init__.py": PY_SERVER, "tests/test_smoke.py": PY_TEST},
            ["tests/test_smoke.py::test_api_answers_over_http"],
        ),
        (
            "typescript",
            {"src/app/index.ts": TS_SERVER, "tests/smoke.test.ts": TS_TEST},
            ["tests.smoke.test.ts::smoke_hello"],
        ),
    ],
)
def test_a_server_on_loopback_answers_inside_the_offline_sandbox(
    provider: SbxSandboxProvider, pack_id: str, files: dict[str, bytes], expected: list[str]
) -> None:
    pack = load_pack(REPO / "packs" / pack_id)
    verdict = verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files={**materialize_template(pack), **files},
        run_id=RunId(f"http-{pack_id}-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=180,
    )
    assert verdict.overall == "passed", [(s.stage, s.status, s.summary) for s in verdict.stages]
