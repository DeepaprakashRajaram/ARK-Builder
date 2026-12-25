"""Real `sbx` sandbox test for B5b: a browser test drives a page on loopback, offline.

Debian's headless Chromium and its libraries (the pack's browser lock) and the
Playwright driver are installed offline by `verify_commit`. The test serves a
page on 127.0.0.1, opens it in the browser, clicks and reads the result, in
both packs. Excluded from the default `tools/check.py` suite; run with
`-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.browser import browser_kit
from ark.verify.verifier import verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"

pytestmark = pytest.mark.sandbox

PAGE_PARTS = (
    "<!doctype html><html lang=en><title>count</title>",
    "<button id=add>Add</button> <output id=count>0</output>",
    "<script>let n = 0; document.getElementById('add').onclick = () => ",
    "{ document.getElementById('count').textContent = String(++n); };</script></html>",
)
PAGE = "".join(PAGE_PARTS)
PY_PAGE = "(\n" + "".join(f"    b{part!r}\n" for part in PAGE_PARTS) + ")"

PY_SERVER = f'''"""A page with a counter, served on the standard library."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = {PY_PAGE}
CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), _Handler)


def hello() -> str:
    return "ok"


__all__ = ["hello", "make_server"]
'''.encode()

PY_TEST = b'''"""The page counts clicks, in a real browser."""

from __future__ import annotations

import threading

from ark_web import check_page, launch
from playwright.sync_api import sync_playwright

from app import make_server


def test_the_page_counts_clicks() -> None:
    server = make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = launch(p)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
            check_page(page)
            assert page.text_content("#count") == "0"
            page.click("#add")
            page.click("#add")
            assert page.text_content("#count") == "2"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
'''

TS_SERVER = f"""import {{ createServer, type Server }} from "node:http";

const PAGE = {PAGE!r};

export function makeServer(): Server {{
  return createServer((_req, res) => {{
    res.writeHead(200, {{
      "content-type": "text/html; charset=utf-8",
      "x-content-type-options": "nosniff",
      "content-security-policy": "default-src 'self'; script-src 'self' 'unsafe-inline'",
    }});
    res.end(PAGE);
  }});
}}

export function hello(): string {{
  return "ok";
}}
""".encode()

TS_TEST = b"""import assert from "node:assert/strict";
import type { AddressInfo } from "node:net";
import { test } from "node:test";
import { makeServer } from "../../src/app/index.ts";
import { checkPage, launch } from "./ark_web.ts";

test("smoke_hello", async () => {
  const server = makeServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const browser = await launch();
  try {
    const { port } = server.address() as AddressInfo;
    const page = await browser.newPage();
    await page.goto(`http://127.0.0.1:${port}/`);
    await checkPage(page);
    await page.click("#add");
    assert.equal(await page.textContent("#count"), "1");
  } finally {
    await browser.close();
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
            {
                "src/app/__init__.py": PY_SERVER,
                "tests/acceptance/test_t1.py": PY_TEST,
                "tests/acceptance/ark_web.py": (
                    REPO / "packs/python/web/ark_web.py.tmpl"
                ).read_bytes(),
            },
            ["tests/acceptance/test_t1.py::test_the_page_counts_clicks"],
        ),
        (
            "typescript",
            {
                "src/app/index.ts": TS_SERVER,
                "tests/acceptance/t1.test.ts": TS_TEST,
                "tests/acceptance/ark_web.ts": (
                    REPO / "packs/typescript/web/ark_web.ts"
                ).read_bytes(),
            },
            ["tests.acceptance.t1.test.ts::smoke_hello"],
        ),
    ],
)
def test_a_browser_test_drives_a_page_inside_the_offline_sandbox(
    provider: SbxSandboxProvider, pack_id: str, files: dict[str, bytes], expected: list[str]
) -> None:
    pack = load_pack(REPO / "packs" / pack_id)
    verdict = verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files={
            **{k: v for k, v in materialize_template(pack).items() if not k.startswith("tests/")},
            **files,
        },
        run_id=RunId(f"browser-{pack_id}-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=240,
        browser=browser_kit(pack, WHEELHOUSE),
    )
    failed = [
        (s.stage, s.stdout[-4000:], s.stderr[-2000:])
        for s in verdict.stages
        if s.status != "passed"
    ]
    assert verdict.overall == "passed", verdict.infra_error or failed


def test_an_inaccessible_page_fails_check_page(provider: SbxSandboxProvider) -> None:
    # A button with no name is a critical axe-core violation: check_page must fail on it.
    pack = load_pack(REPO / "packs" / "python")
    unnamed = PY_SERVER.replace(b"b'<button id=add>Add</button>", b"b'<button id=add></button>")
    assert unnamed != PY_SERVER
    verdict = verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files={
            **{k: v for k, v in materialize_template(pack).items() if not k.startswith("tests/")},
            "src/app/__init__.py": unnamed,
            "tests/acceptance/test_t1.py": PY_TEST,
            "tests/acceptance/ark_web.py": (REPO / "packs/python/web/ark_web.py.tmpl").read_bytes(),
        },
        run_id=RunId("browser-a11y-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=["tests/acceptance/test_t1.py::test_the_page_counts_clicks"],
        timeout_s=240,
        browser=browser_kit(pack, WHEELHOUSE),
    )
    test = next(s for s in verdict.stages if s.stage == "test")
    assert test.status == "failed" and "button-name" in test.stdout, test.stdout[-2000:]


def test_a_page_without_its_security_headers_fails_check_page(provider: SbxSandboxProvider) -> None:
    # B7: check_page asserts X-Content-Type-Options and a Content-Security-Policy.
    pack = load_pack(REPO / "packs" / "python")
    bare = PY_SERVER.replace(
        b'        self.send_header("X-Content-Type-Options", "nosniff")\n', b""
    )
    assert bare != PY_SERVER
    verdict = verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files={
            **{k: v for k, v in materialize_template(pack).items() if not k.startswith("tests/")},
            "src/app/__init__.py": bare,
            "tests/acceptance/test_t1.py": PY_TEST,
            "tests/acceptance/ark_web.py": (REPO / "packs/python/web/ark_web.py.tmpl").read_bytes(),
        },
        run_id=RunId("browser-headers-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=["tests/acceptance/test_t1.py::test_the_page_counts_clicks"],
        timeout_s=240,
        browser=browser_kit(pack, WHEELHOUSE),
    )
    test = next(s for s in verdict.stages if s.stage == "test")
    assert test.status == "failed" and "nosniff" in test.stdout, test.stdout[-2000:]
