"""Known vulnerabilities of an exact package version, from OSV (implements `Advisories`, B7).

Standard library only; one HTTPS POST to `api.osv.dev` per package. It never
raises: a failure comes back as an error the handover shows.
"""

from __future__ import annotations

import json

from .index import OSV_URL, Fetch, _list, _obj, urllib_fetch  # pyright: ignore[reportPrivateUsage]

ECOSYSTEMS = frozenset({"PyPI", "npm"})


class OsvAdvisories:
    def __init__(self, fetch: Fetch = urllib_fetch) -> None:
        self._fetch = fetch

    def known(self, ecosystem: str, name: str, version: str) -> tuple[tuple[str, ...], str]:
        if ecosystem not in ECOSYSTEMS or not name or not version:
            return (), f"cannot audit {ecosystem} {name} {version}"
        query = {"package": {"name": name, "ecosystem": ecosystem}, "version": version}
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


__all__ = ["ECOSYSTEMS", "OsvAdvisories"]
