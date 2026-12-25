"""Real `sbx` sandbox test for B10a: an installable web app, on a phone, offline.

The app serves its page, a manifest, a service worker and an SVG icon on
127.0.0.1. The test opens it on a phone through ARK's helper
(`mobile_page`/`mobilePage`), checks it installs (`check_installable`), taps,
then goes offline and reloads: the service worker serves it. In both packs,
through `verify_commit` exactly as the build runs it. Excluded from the default
`tools/check.py` suite; run with `-m sandbox`.
"""

from __future__ import annotations

import json
import pprint
import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.browser import browser_kit
from ark.verify.verifier import VerificationVerdict, verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"

pytestmark = pytest.mark.sandbox

INDEX = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    '<title>Count</title><link rel="manifest" href="/manifest.webmanifest">'
    '<link rel="stylesheet" href="/app.css"></head><body><main><h1>Count</h1>'
    '<button id="add" type="button">Add one</button> <output id="count">0</output>'
    '</main><script src="/app.js"></script></body></html>'
)
CSS = "body { font: 18px sans-serif; margin: 16px; } button { min-width: 48px; min-height: 48px; }"
JS = (
    "let n = 0;"
    "document.getElementById('add').addEventListener('click', () => {"
    " document.getElementById('count').textContent = String(++n); });"
    "if ('serviceWorker' in navigator) { navigator.serviceWorker.register('/sw.js'); }"
)
SW = (
    "const FILES = ['/', '/app.js', '/app.css', '/manifest.webmanifest', '/icon.svg'];"
    "self.addEventListener('install', (e) => {"
    " e.waitUntil(caches.open('v1').then((c) => c.addAll(FILES))); self.skipWaiting(); });"
    "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));"
    "self.addEventListener('fetch', (e) => {"
    " e.respondWith(caches.match(e.request).then((r) => r || fetch(e.request))); });"
)
MANIFEST = json.dumps(
    {
        "name": "Count",
        "short_name": "Count",
        "start_url": "/",
        "display": "standalone",
        "theme_color": "#1d4ed8",
        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
    }
)
ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" fill="#1d4ed8"/></svg>'
)
ROUTES = {
    "/": ("text/html; charset=utf-8", INDEX),
    "/app.css": ("text/css", CSS),
    "/app.js": ("text/javascript", JS),
    "/sw.js": ("text/javascript", SW),
    "/manifest.webmanifest": ("application/manifest+json", MANIFEST),
    "/icon.svg": ("image/svg+xml", ICON),
}
CSP = "default-src 'self'"


def py_server(routes: dict[str, tuple[str, str]]) -> bytes:
    """The app on the standard library; its routes within the project's line length."""
    source = pprint.pformat(routes, width=90)
    return f'''"""An installable counter app, served on the standard library."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROUTES: dict[str, tuple[str, str]] = {source}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        kind, body = ROUTES.get(self.path, ("text/plain", "not found"))
        data = body.encode("utf-8")
        self.send_response(200 if self.path in ROUTES else 404)
        self.send_header("Content-Type", kind)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", {CSP!r})
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), _Handler)


def hello() -> str:
    return "ok"


__all__ = ["hello", "make_server"]
'''.encode()


PY_SERVER = py_server(ROUTES)

PY_TEST = b'''"""The app installs, counts taps on a phone, and opens offline."""

from __future__ import annotations

import threading

from ark_web import check_installable, launch, mobile_page
from playwright.sync_api import sync_playwright

from app import make_server


def test_the_app_counts_taps_and_opens_offline() -> None:
    server = make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = launch(p)
            page = mobile_page(browser)
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
            check_installable(page)
            page.locator("#add").tap()
            assert page.text_content("#count") == "1"
            ready: object = page.evaluate("navigator.serviceWorker.ready.then(() => true)")
            assert ready is True
            page.context.set_offline(True)
            page.reload()
            assert page.text_content("h1") == "Count"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
'''

TS_SERVER = f"""import {{ createServer, type Server }} from "node:http";

const ROUTES: Record<string, [string, string]> = {json.dumps(ROUTES)};

export function makeServer(): Server {{
  return createServer((req, res) => {{
    const route = ROUTES[req.url ?? ""];
    res.writeHead(route ? 200 : 404, {{
      "content-type": route ? route[0] : "text/plain",
      "x-content-type-options": "nosniff",
      "content-security-policy": {json.dumps(CSP)},
    }});
    res.end(route ? route[1] : "not found");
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
import { checkInstallable, launch, mobilePage } from "./ark_web.ts";

test("smoke_hello", async () => {
  const server = makeServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const browser = await launch();
  try {
    const { port } = server.address() as AddressInfo;
    const page = await mobilePage(browser);
    await page.goto(`http://127.0.0.1:${port}/`);
    await checkInstallable(page);
    await page.locator("#add").tap();
    assert.equal(await page.textContent("#count"), "1");
    assert.equal(await page.evaluate(() => navigator.serviceWorker.ready.then(() => true)), true);
    await page.context().setOffline(true);
    await page.reload();
    assert.equal(await page.textContent("h1"), "Count");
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


def verify(
    provider: SbxSandboxProvider, pack_id: str, files: dict[str, bytes], expected: list[str]
) -> VerificationVerdict:
    pack = load_pack(REPO / "packs" / pack_id)
    return verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files={
            **{k: v for k, v in materialize_template(pack).items() if not k.startswith("tests/")},
            **files,
        },
        run_id=RunId(f"mobile-{pack_id}-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=240,
        browser=browser_kit(pack, WHEELHOUSE),
    )


def show(verdict: VerificationVerdict) -> object:
    return (
        [(s.stage, s.status, s.summary, (s.stdout + s.stderr)[-1500:]) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )


PY_FILES = {
    "src/app/__init__.py": PY_SERVER,
    "tests/acceptance/test_t1.py": PY_TEST,
    "tests/acceptance/ark_web.py": (REPO / "packs/python/web/ark_web.py.tmpl").read_bytes(),
}
PY_IDS = ["tests/acceptance/test_t1.py::test_the_app_counts_taps_and_opens_offline"]


@pytest.mark.parametrize(
    ("pack_id", "files", "expected"),
    [
        ("python", PY_FILES, PY_IDS),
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
def test_an_installable_app_works_on_a_phone_and_offline(
    provider: SbxSandboxProvider, pack_id: str, files: dict[str, bytes], expected: list[str]
) -> None:
    verdict = verify(provider, pack_id, files, expected)
    assert verdict.overall == "passed", show(verdict)


def without(path: str, text: str, instead: str = "") -> dict[str, tuple[str, str]]:
    kind, body = ROUTES[path]
    assert text in body
    return {**ROUTES, path: (kind, body.replace(text, instead))}


@pytest.mark.parametrize(
    ("routes", "problem"),
    [
        (without("/", '<link rel="manifest" href="/manifest.webmanifest">'), "manifest"),
        (without("/app.js", "navigator.serviceWorker.register('/sw.js');"), "service worker"),
        (
            without("/app.css", "min-width: 48px; min-height: 48px;", "width: 20px; height: 20px;"),
            "tap targets",
        ),
    ],
)
def test_check_installable_refuses_what_stops_an_install(
    provider: SbxSandboxProvider, routes: dict[str, tuple[str, str]], problem: str
) -> None:
    files = {**PY_FILES, "src/app/__init__.py": py_server(routes)}
    verdict = verify(provider, "python", files, PY_IDS)
    test = next(s for s in verdict.stages if s.stage == "test")
    out = test.stdout + test.stderr
    assert verdict.overall == "failed" and test.status == "failed", show(verdict)
    assert "installable" in out and problem in out, out[-2000:]
