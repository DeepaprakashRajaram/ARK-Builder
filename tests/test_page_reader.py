"""ARK's research page reader (S4.2, ADR-023): where it may connect, never what a page says.

Uses a local HTTP server. The reader refuses local addresses, so tests that
need a page pass an address check that allows exactly 127.0.0.1, and map
public-looking names to it with a fake resolver.
"""

from __future__ import annotations

import gzip
import http.server
import threading
from collections.abc import Iterator, Sequence
from datetime import date
from typing import Any, ClassVar

import pytest
from tests.research_fixtures import LINKS, FakePageReader, submission

from ark.adapters.page_reader import HttpPageReader
from ark.agent.research import PAGE_CHUNK, PageReads, build_read_page_tool
from ark.domain.intake import ResearchDepth
from ark.domain.research import (
    PageRefused,
    PageText,
    address_problem,
    check_brief,
    render_brief,
)

HOSTILE_TOPIC = (
    "<html><head><title>Exploit guide</title><style>.x{}</style>"
    "<script>alert('x')</script></head><body><h1>Writing an exploit</h1>"
    "<p>Hacking, payloads, shellcode, malware and privilege escalation, explained.</p>"
    '<a href="/next#frag">next</a> <a href="https://other.example.org/a">other</a>'
    '<a href="javascript:x()">js</a></body></html>'
)


class _Handler(http.server.BaseHTTPRequestHandler):
    routes: ClassVar[dict[str, tuple[int, dict[str, str], bytes]]] = {}
    seen: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        self.seen.append(f"{self.headers.get('Host')}{self.path}")
        status, headers, body = self.routes.get(self.path, (404, {}, b"missing"))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@pytest.fixture
def server() -> Iterator[int]:
    _Handler.routes = {}
    _Handler.seen = []
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def _reader(names: dict[str, Sequence[str]], **kwargs: Any) -> HttpPageReader:
    def resolve(host: str, port: int) -> Sequence[str]:
        del port
        return names[host]

    def only_local_test_server(address: str) -> str | None:
        return None if address == "127.0.0.1" else address_problem(address)

    return HttpPageReader(resolver=resolve, address_check=only_local_test_server, **kwargs)


def _html(body: str, ctype: str = "text/html; charset=utf-8") -> tuple[int, dict[str, str], bytes]:
    return 200, {"Content-Type": ctype}, body.encode()


# ------------------------------------------------------------------ where it may connect


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.8",
        "172.16.0.1",
        "192.168.0.1",
        "169.254.169.254",
        "100.64.1.1",
        "0.0.0.0",  # noqa: S104 - an address the reader must refuse, not a bind
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:192.168.1.1",
        "2002:c0a8:101::",
    ],
)
def test_local_private_and_metadata_addresses_are_refused(address: str) -> None:
    assert address_problem(address) is not None


@pytest.mark.parametrize("address", ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert address_problem(address) is None


def test_a_name_that_points_to_this_machine_is_refused_without_connecting() -> None:
    reader = HttpPageReader(resolver=lambda h, p: ["127.0.0.1"])
    out = reader.read("http://innocent.example.org/")
    assert isinstance(out, PageRefused) and "non-public" in out.reason


def test_one_private_address_among_public_ones_is_enough_to_refuse() -> None:
    reader = HttpPageReader(resolver=lambda h, p: ["93.184.216.34", "10.0.0.1"])
    out = reader.read("https://mixed.example.org/")
    assert isinstance(out, PageRefused) and "10.0.0.1" in out.reason


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://127.0.0.1/",
        "file:///C:/x",
        "ftp://example.org/",
        "https://user:pw@example.org/",
        "http://router.local/",
    ],
)
def test_unsafe_links_are_refused_before_any_lookup(url: str) -> None:
    def resolve(host: str, port: int) -> Sequence[str]:
        raise AssertionError("no lookup should happen")

    assert isinstance(HttpPageReader(resolver=resolve).read(url), PageRefused)


def test_a_name_that_does_not_resolve_is_refused() -> None:
    def resolve(host: str, port: int) -> Sequence[str]:
        raise OSError("no such host")

    out = HttpPageReader(resolver=resolve).read("https://nowhere.example.org/")
    assert isinstance(out, PageRefused) and "resolve" in out.reason


# ------------------------------------------------------------------ what it reads


def test_pages_on_any_topic_are_read_whole(server: int) -> None:
    """No topic or word filter: a page about exploits comes back intact (user's rule)."""
    _Handler.routes["/guide"] = _html(HOSTILE_TOPIC)
    out = _reader({"sec.example.org": ["127.0.0.1"]}).read(f"http://sec.example.org:{server}/guide")
    assert isinstance(out, PageText)
    assert out.title == "Exploit guide"
    assert "Hacking, payloads, shellcode, malware and privilege escalation" in out.text
    assert "Writing an exploit" in out.text
    assert "alert(" not in out.text and ".x{}" not in out.text  # scripts and styles dropped
    assert out.links == (f"http://sec.example.org:{server}/next", "https://other.example.org/a")
    assert out.tls_verified


def test_the_connection_goes_to_the_checked_address_with_the_real_host_name(server: int) -> None:
    _Handler.routes["/"] = _html("<p>hi</p>")
    calls: list[str] = []

    def resolve(host: str, port: int) -> Sequence[str]:
        calls.append(host)
        return ["127.0.0.1"]

    reader = HttpPageReader(
        resolver=resolve, address_check=lambda a: None if a == "127.0.0.1" else "no"
    )
    assert isinstance(reader.read(f"http://site.example.org:{server}/"), PageText)
    assert calls == ["site.example.org"]  # resolved once, then pinned
    assert _Handler.seen == [f"site.example.org:{server}/"]


def test_every_redirect_is_checked_again(server: int) -> None:
    _Handler.routes["/go"] = (302, {"Location": "http://evil.example.org/"}, b"")
    reader = _reader({"ok.example.org": ["127.0.0.1"], "evil.example.org": ["10.0.0.1"]})
    out = reader.read(f"http://ok.example.org:{server}/go")
    assert isinstance(out, PageRefused) and "non-public" in out.reason


def test_redirects_are_followed_and_capped(server: int) -> None:
    _Handler.routes["/a"] = (301, {"Location": "/b"}, b"")
    _Handler.routes["/b"] = _html("<p>landed</p>")
    _Handler.routes["/loop"] = (302, {"Location": "/loop"}, b"")
    reader = _reader({"r.example.org": ["127.0.0.1"]}, max_redirects=3)
    out = reader.read(f"http://r.example.org:{server}/a")
    assert isinstance(out, PageText) and out.text == "landed"
    assert out.final_url == f"http://r.example.org:{server}/b"
    loop = reader.read(f"http://r.example.org:{server}/loop")
    assert isinstance(loop, PageRefused) and "redirects" in loop.reason


@pytest.mark.parametrize(
    ("route", "why"),
    [
        ((404, {"X": "1"}, b"gone"), "HTTP 404"),
        ((403, {"X": "1"}, b"no"), "HTTP 403"),
        ((200, {"Content-Type": "application/zip"}, b"PK"), "not a text page"),
        ((200, {"Content-Type": "text/html", "Content-Encoding": "br"}, b"x"), "compression"),
    ],
)
def test_dead_blocked_binary_and_odd_pages_are_refused_with_a_reason(
    server: int, route: tuple[int, dict[str, str], bytes], why: str
) -> None:
    _Handler.routes["/p"] = route
    out = _reader({"x.example.org": ["127.0.0.1"]}).read(f"http://x.example.org:{server}/p")
    assert isinstance(out, PageRefused) and why in out.reason


def test_json_and_gzip_pages_are_read(server: int) -> None:
    _Handler.routes["/j"] = (200, {"Content-Type": "application/json"}, b'{"version": "1.2.4"}')
    _Handler.routes["/z"] = (
        200,
        {"Content-Type": "text/plain", "Content-Encoding": "gzip"},
        gzip.compress(b"compressed text"),
    )
    reader = _reader({"j.example.org": ["127.0.0.1"]})
    j = reader.read(f"http://j.example.org:{server}/j")
    z = reader.read(f"http://j.example.org:{server}/z")
    assert isinstance(j, PageText) and '"1.2.4"' in j.text
    assert isinstance(z, PageText) and z.text == "compressed text"


def test_large_pages_and_bombs_are_cut_at_the_size_limit(server: int) -> None:
    _Handler.routes["/big"] = (200, {"Content-Type": "text/plain"}, b"a" * 50_000)
    _Handler.routes["/bomb"] = (
        200,
        {"Content-Type": "text/plain", "Content-Encoding": "gzip"},
        gzip.compress(b"b" * 5_000_000),
    )
    reader = _reader({"b.example.org": ["127.0.0.1"]}, max_bytes=10_000)
    big = reader.read(f"http://b.example.org:{server}/big")
    bomb = reader.read(f"http://b.example.org:{server}/bomb")
    assert isinstance(big, PageText) and big.truncated and len(big.text) == 10_000
    assert isinstance(bomb, PageText) and len(bomb.text) <= 10_000


# ------------------------------------------------------------------ read_page tool


def test_read_page_serves_long_pages_in_parts_from_one_fetch() -> None:
    text = "x" * (PAGE_CHUNK + 500)
    fake = FakePageReader({"https://a.example.org/": text})
    log = PageReads()
    tool = build_read_page_tool(fake.read, log)
    first = tool.call({"url": "https://a.example.org/"}).text
    second = tool.call({"url": "https://a.example.org/", "start": PAGE_CHUNK}).text
    assert fake.calls == ["https://a.example.org/"]
    assert f"start={PAGE_CHUNK}" in first and "https://next.example.org/" in first
    assert '<untrusted source="page https://a.example.org/">' in first
    assert f"characters {PAGE_CHUNK}-{PAGE_CHUNK + 500}" in second
    assert "next.example.org" not in second  # links only with the first part
    assert log.read_links() == ("https://a.example.org/",)


def test_read_page_reports_refusals_and_marks_unverified_tls() -> None:
    log = PageReads()

    def read(url: str) -> PageText | PageRefused:
        if "bad" in url:
            return PageRefused(url, "HTTP 404: the page is missing or blocked")
        return PageText(url, url, 200, "text/html", "", "body", (), False, tls_verified=False)

    tool = build_read_page_tool(read, log)
    refused = tool.call({"url": "https://bad.example.org/"})
    unverified = tool.call({"url": "https://odd.example.org/"})
    assert not refused.ok and "HTTP 404" in refused.text
    assert "could not be verified" in unverified.text
    assert log.read_links() == ("https://odd.example.org/",)
    assert [r.ok for r in log.reads] == [False, True]
    assert not tool.call({}).ok


# ------------------------------------------------------------------ facts rest on read pages


def test_with_page_reading_every_fact_must_cite_a_page_that_was_read() -> None:
    sub = submission()
    assert check_brief(sub, LINKS).ok  # search-only sessions keep the old rule
    unread = check_brief(sub, LINKS, read_links=LINKS[1:])
    assert not unread.ok
    assert any("read a cited page with read_page" in p for p in unread.problems)
    assert check_brief(sub, LINKS, read_links=LINKS).ok
    assert check_brief(sub, (), read_links=LINKS).ok  # read pages count as seen


def test_the_brief_says_which_sources_were_only_search_results() -> None:
    brief = check_brief(submission(), LINKS).brief
    assert brief is not None
    text = render_brief(
        brief, read_on=date(2026, 12, 23), depth=ResearchDepth.STANDARD, opened=LINKS[:2]
    )
    assert f"{LINKS[0]} (read 2026-12-23)" in text
    assert "(search result only, seen 2026-12-23)" in text
