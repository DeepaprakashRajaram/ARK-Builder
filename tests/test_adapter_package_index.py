"""The PyPI and OSV reader for design vetting, with a fake fetch (no network)."""

from __future__ import annotations

import json
from datetime import date

import pytest

from ark.adapters.package_index import PypiIndex, urllib_fetch
from ark.adapters.package_index.index import OSV_URL

PYPI = {
    "info": {"version": "2.1", "requires_python": ">=3.9", "license_expression": "MIT"},
    "urls": [{"upload_time_iso_8601": "2026-05-02T10:00:00.000000Z", "yanked": False}],
    "releases": {
        "1.0": [{"upload_time_iso_8601": "2020-01-01T00:00:00Z"}],
        "2.1": [{"upload_time_iso_8601": "2026-05-02T10:00:00.000000Z"}],
    },
}


class FakeFetch:
    def __init__(self, routes: dict[str, tuple[int, bytes] | Exception]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, bytes | None]] = []

    def __call__(self, url: str, data: bytes | None) -> tuple[int, bytes]:
        self.calls.append((url, data))
        found = self.routes[url]
        if isinstance(found, Exception):
            raise found
        return found


def _index(osv: tuple[int, bytes] | Exception = (200, b"{}")) -> tuple[PypiIndex, FakeFetch]:
    fetch = FakeFetch(
        {
            "https://pypi.org/pypi/click/json": (200, json.dumps(PYPI).encode()),
            "https://pypi.org/pypi/nope/json": (404, b""),
            OSV_URL: osv,
        }
    )
    return PypiIndex(fetch), fetch


def test_facts_come_from_pypi_and_osv() -> None:
    index, fetch = _index(
        (200, json.dumps({"vulns": [{"id": "GHSA-1"}, {"id": "GHSA-1"}]}).encode())
    )
    facts = index.facts("click")
    assert facts.found and facts.latest == "2.1" and facts.licence == "MIT"
    assert facts.last_release == date(2026, 5, 2) and not facts.yanked
    assert facts.requires_python == ">=3.9" and facts.vulns == ("GHSA-1",)
    query = json.loads(fetch.calls[1][1] or b"{}")
    assert query == {"package": {"name": "click", "ecosystem": "PyPI"}, "version": "2.1"}


def test_an_unknown_name_and_an_invalid_name() -> None:
    index, fetch = _index()
    assert not index.facts("nope").found and not index.facts("nope").error
    bad = index.facts("click; rm -rf /")
    assert not bad.found and all("rm" not in url for url, _ in fetch.calls)


def test_failures_come_back_as_errors_never_raised() -> None:
    index, _ = _index(OSError("no route"))
    facts = index.facts("click")
    assert facts.found and "OSV unreachable" in facts.error
    offline = PypiIndex(FakeFetch({"https://pypi.org/pypi/click/json": OSError("down")}))
    assert "PyPI unreachable" in offline.facts("click").error


def test_the_real_fetch_only_goes_to_the_two_hosts() -> None:
    with pytest.raises(OSError, match="not a package index address"):
        urllib_fetch("https://example.org/pypi/click/json", None)
