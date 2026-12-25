"""`PageReader` over plain HTTP(S) from ARK's own process (S4.2, ADR-023).

Research reads public web pages through this, not through Claude Code's
`WebFetch` (which runs on this machine with no address limits).

Limits are about where it connects and how much it reads, never about what a
page says: no topic, keyword or category filtering.

- Only `http`/`https` links with a public host name (`link_problem`).
- The name is resolved first, every address it gives must be public
  (`address_problem`), and the connection goes to that checked address, so a
  second DNS answer cannot redirect it (DNS rebinding). TLS still checks the
  certificate for the host name.
- Each redirect is checked the same way, at most `max_redirects` of them.
- No proxies, cookies or credentials. GET only.
- A site whose certificate chain does not verify here (often a missing
  intermediate certificate, which browsers fetch for themselves) is read
  again without verification, from the same checked address, and marked
  `tls_verified=False` so the session and the user can see it.
- Text-like content only, at most `max_bytes` read within `deadline_s`.
"""

from __future__ import annotations

import html
import http.client
import socket
import ssl
import time
import urllib.parse
import zlib
from collections.abc import Callable, Sequence
from html.parser import HTMLParser

from ark.domain.research import (
    PageRefused,
    PageResult,
    PageText,
    address_problem,
    link_problem,
)

Resolver = Callable[[str, int], Sequence[str]]

USER_AGENT = "Mozilla/5.0 (compatible; ARK-research/0.1)"
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_TEXT_TYPES = ("text/", "application/json", "application/xhtml", "application/xml")
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "head", "iframe"})
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "ul",
        "ol",
        "tr",
        "td",
        "th",
        "table",
        "pre",
        "section",
        "article",
        "header",
        "footer",
        "nav",
        "main",
        "aside",
        "blockquote",
        "dt",
        "dd",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "code",
        "figure",
        "figcaption",
    }
)
MAX_LINKS = 100
_ACCEPT = "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.5"


def _is_text(ctype: str) -> bool:
    low = ctype.lower()
    return low.startswith(_TEXT_TYPES) or "+json" in low or "+xml" in low


def system_resolver(host: str, port: int) -> Sequence[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class _CertFailed:
    """The certificate chain did not verify; the caller retries without verification."""


def _unverified_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


_UNVERIFIED = _unverified_context()


class _PinnedHTTP(http.client.HTTPConnection):
    """HTTP to an address ARK already checked, never a fresh DNS answer."""

    def __init__(self, host: str, port: int, address: str, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to a checked address; the certificate is still checked for the host name."""

    def __init__(
        self, host: str, port: int, address: str, timeout: float, context: ssl.SSLContext
    ) -> None:
        super().__init__(host, port, timeout=timeout, context=context)
        self._address = address
        self._tls = context

    def connect(self) -> None:
        raw = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)


class _TextExtractor(HTMLParser):
    """Visible text, the title and the page's links, from HTML."""

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base = base
        self._skip = 0
        self._in_title = False
        self.title = ""
        self.parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "a" and len(self.links) < MAX_LINKS:
            href = dict(attrs).get("href")
            if href:
                link = urllib.parse.urljoin(self._base, href.strip()).split("#", 1)[0]
                if link.startswith(("http://", "https://")) and link not in self.links:
                    self.links.append(link)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        out: list[str] = []
        for line in lines:
            if line or (out and out[-1]):
                out.append(line)
        return "\n".join(out).strip()


class HttpPageReader:
    """`ark.domain.ports.PageReader` for public web pages."""

    def __init__(
        self,
        *,
        resolver: Resolver = system_resolver,
        address_check: Callable[[str], str | None] = address_problem,
        timeout_s: float = 10.0,
        deadline_s: float = 25.0,
        max_bytes: int = 3_000_000,
        max_redirects: int = 5,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        self._resolve = resolver
        self._address_check = address_check
        self._timeout = timeout_s
        self._deadline = deadline_s
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._tls = tls or ssl.create_default_context()

    def read(self, url: str) -> PageResult:
        current = url.strip()
        for _ in range(self._max_redirects + 1):
            outcome = self._fetch_once(url, current, verify=True)
            if isinstance(outcome, _CertFailed):
                outcome = self._fetch_once(url, current, verify=False)
            if isinstance(outcome, str):
                current = outcome  # a redirect, checked again on the next hop
                continue
            if isinstance(outcome, _CertFailed):
                return PageRefused(url, "could not read the page (TLS)")
            return outcome
        return PageRefused(url, f"more than {self._max_redirects} redirects")

    def _fetch_once(
        self, url: str, current: str, *, verify: bool
    ) -> PageResult | str | _CertFailed:
        problem = link_problem(current)
        if problem is not None:
            return PageRefused(url, problem)
        parts = urllib.parse.urlsplit(current)
        host = parts.hostname or ""
        https = parts.scheme == "https"
        port = parts.port or (443 if https else 80)
        try:
            addresses = list(self._resolve(host, port))
        except (OSError, UnicodeError):
            return PageRefused(url, f"could not resolve {host}")
        if not addresses:
            return PageRefused(url, f"{host} has no address")
        for address in addresses:
            bad = self._address_check(address)
            if bad is not None:
                return PageRefused(url, f"{host} points to a non-public address: {bad}")
        conn: http.client.HTTPConnection = (
            _PinnedHTTPS(
                host, port, addresses[0], self._timeout, self._tls if verify else _UNVERIFIED
            )
            if https
            else _PinnedHTTP(host, port, addresses[0], self._timeout)
        )
        target = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        try:
            conn.request(
                "GET",
                target,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": _ACCEPT,
                    "Accept-Encoding": "gzip, deflate",
                    "Accept-Language": "en",
                },
            )
            resp = conn.getresponse()
            if resp.status in _REDIRECTS:
                location = resp.getheader("Location")
                if not location:
                    return PageRefused(url, f"HTTP {resp.status} without a Location")
                return urllib.parse.urljoin(current, location.strip())
            if resp.status >= 400:
                return PageRefused(url, f"HTTP {resp.status}: the page is missing or blocked")
            ctype = resp.getheader("Content-Type", "") or ""
            if ctype and not _is_text(ctype):
                return PageRefused(url, f"not a text page ({ctype.split(';')[0]})")
            body, cut = self._read_body(resp)
            body = self._decode_transfer(resp.getheader("Content-Encoding", "") or "", body)
            if body is None:
                return PageRefused(url, "the page's compression is not supported or too large")
            charset = resp.headers.get_content_charset() or "utf-8"
            try:
                raw_text = body.decode(charset, errors="replace")
            except LookupError:
                raw_text = body.decode("utf-8", errors="replace")
        except ssl.SSLCertVerificationError:
            if verify:
                return _CertFailed()
            return PageRefused(url, "could not read the page (TLS)")
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            return PageRefused(url, f"could not read the page ({type(exc).__name__})")
        finally:
            conn.close()
        if "html" in ctype.lower() or (not ctype and "<html" in raw_text[:2000].lower()):
            extractor = _TextExtractor(current)
            extractor.feed(raw_text)
            extractor.close()
            return PageText(
                url,
                current,
                resp.status,
                ctype,
                html.unescape(" ".join(extractor.title.split())),
                extractor.text(),
                tuple(extractor.links),
                cut,
                verify or not https,
            )
        return PageText(
            url, current, resp.status, ctype, "", raw_text, (), cut, verify or not https
        )

    def _read_body(self, resp: http.client.HTTPResponse) -> tuple[bytes, bool]:
        end = time.monotonic() + self._deadline
        chunks: list[bytes] = []
        total = 0
        while total <= self._max_bytes:
            if time.monotonic() > end:
                return b"".join(chunks), True
            chunk = resp.read(65536)
            if not chunk:
                return b"".join(chunks), False
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)[: self._max_bytes], True

    def _decode_transfer(self, encoding: str, body: bytes) -> bytes | None:
        enc = encoding.strip().lower()
        if enc in ("", "identity"):
            return body
        if enc not in ("gzip", "deflate", "x-gzip"):
            return None
        wbits = 31 if enc in ("gzip", "x-gzip") else zlib.MAX_WBITS
        inflater = zlib.decompressobj(wbits)
        try:
            out = inflater.decompress(body, self._max_bytes)
        except zlib.error:
            if enc == "deflate":
                try:
                    out = zlib.decompressobj(-zlib.MAX_WBITS).decompress(body, self._max_bytes)
                except zlib.error:
                    return None
            else:
                return None
        return out


__all__ = ["USER_AGENT", "HttpPageReader", "Resolver", "system_resolver"]
