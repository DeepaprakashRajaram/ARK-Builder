"""Reads PyPI metadata and OSV advisories for one package (implements `PackageIndex`).

Standard library only. It connects to two fixed public hosts, `pypi.org` and
`api.osv.dev`, over HTTPS with certificate checks, and never raises: a
failure comes back as facts with `error` set, which ARK shows at the gate.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
from typing import cast

from ark.domain.vetting import PackageFacts

PYPI_URL = "https://pypi.org/pypi/{name}/json"
OSV_URL = "https://api.osv.dev/v1/query"
NPM_REGISTRY = "https://registry.npmjs.org/"
MAX_BYTES = 32 * 1024 * 1024
_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")

#: (url, POST body or None) -> (HTTP status, body bytes). Raises OSError on failure.
Fetch = Callable[[str, bytes | None], tuple[int, bytes]]


def urllib_fetch(url: str, data: bytes | None, *, timeout_s: float = 15.0) -> tuple[int, bytes]:
    headers = {"Accept": "application/json", "User-Agent": "ARK-vetting/0.1"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if not url.startswith(("https://pypi.org/", "https://api.osv.dev/", NPM_REGISTRY)):
        raise OSError(f"not a package index address: {url[:80]}")
    method = "POST" if data else "GET"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - fixed https hosts
            body = resp.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise OSError("response too large")
            return int(getattr(resp, "status", 200)), body
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _obj(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _day(text: object) -> date | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _licence(info: dict[str, object]) -> str:
    for key in ("license_expression", "license"):
        value = info.get(key)
        if isinstance(value, str) and value.strip() and len(value) <= 80:
            return value.strip()
    for c in _list(info.get("classifiers")):
        if isinstance(c, str) and c.startswith("License ::"):
            return c.split("::")[-1].strip()
    return "unknown"


class PypiIndex:
    def __init__(self, fetch: Fetch = urllib_fetch) -> None:
        self._fetch = fetch

    def facts(self, name: str) -> PackageFacts:
        clean = name.strip()
        if not _NAME.fullmatch(clean):
            return PackageFacts(clean, found=False)
        url = PYPI_URL.format(name=urllib.parse.quote(clean, safe=""))
        try:
            status, body = self._fetch(url, None)
        except (OSError, ValueError) as exc:
            return PackageFacts(clean, found=False, error=f"PyPI unreachable: {exc}")
        if status == 404:
            return PackageFacts(clean, found=False)
        if status != 200:
            return PackageFacts(clean, found=False, error=f"PyPI returned HTTP {status}")
        try:
            data = _obj(json.loads(body.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return PackageFacts(clean, found=False, error=f"PyPI sent unreadable JSON: {exc}")
        info = _obj(data.get("info"))
        latest = str(info.get("version") or "")
        files = _list(data.get("urls"))
        uploads = [_day(_obj(f).get("upload_time_iso_8601")) for f in files]
        for release in _obj(data.get("releases")).values():
            uploads += [_day(_obj(f).get("upload_time_iso_8601")) for f in _list(release)]
        days = [d for d in uploads if d is not None]
        yanked = bool(files) and all(_obj(f).get("yanked") is True for f in files)
        vulns, error = self._osv(clean, latest)
        return PackageFacts(
            name=clean,
            found=True,
            latest=latest,
            last_release=max(days) if days else None,
            yanked=yanked or info.get("yanked") is True,
            requires_python=str(info.get("requires_python") or ""),
            licence=_licence(info),
            vulns=vulns,
            error=error,
        )

    def _osv(self, name: str, version: str) -> tuple[tuple[str, ...], str]:
        if not version:
            return (), ""
        query = {"package": {"name": name, "ecosystem": "PyPI"}, "version": version}
        try:
            status, body = self._fetch(OSV_URL, json.dumps(query).encode("utf-8"))
        except (OSError, ValueError) as exc:
            return (), f"OSV unreachable: {exc}"
        if status != 200:
            return (), f"OSV returned HTTP {status}"
        try:
            data = _obj(json.loads(body.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return (), f"OSV sent unreadable JSON: {exc}"
        ids = [str(_obj(v).get("id")) for v in _list(data.get("vulns")) if _obj(v).get("id")]
        return tuple(dict.fromkeys(ids)), ""
