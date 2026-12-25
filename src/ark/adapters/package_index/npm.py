"""Reads npm registry metadata and OSV advisories for one package (implements `PackageIndex`).

B4b. Standard library only; it connects to `registry.npmjs.org` and
`api.osv.dev` over HTTPS and never raises: a failure comes back as facts with
`error` set.

`facts("name")` describes the latest version (design vetting). `facts("name@1.2.3")`
describes that exact version (the resolved packages): its deprecation, its
install scripts and the advisories OSV has for it.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import date

from ark.domain.vetting import PackageFacts

from .index import NPM_REGISTRY, OSV_URL, Fetch, _day, _list, _obj, urllib_fetch  # pyright: ignore[reportPrivateUsage]

_NAME = re.compile(r"^(@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]{0,213}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
#: Scripts npm runs on install (and `binding.gyp`, which it builds): ARK runs none.
_INSTALL_SCRIPTS = ("preinstall", "install", "postinstall")


def split_key(key: str) -> tuple[str, str]:
    """(`name`, `version`) from `name` or `name@version`; scoped names keep their `@`."""
    at = key.find("@", 1)
    return (key, "") if at == -1 else (key[:at], key[at + 1 :])


def _licence(doc: dict[str, object]) -> str:
    value = doc.get("license")
    if isinstance(value, str) and value.strip() and len(value) <= 80:
        return value.strip()
    kind = _obj(value).get("type")
    return str(kind) if isinstance(kind, str) and kind else "unknown"


class NpmIndex:
    def __init__(self, fetch: Fetch = urllib_fetch) -> None:
        self._fetch = fetch

    def facts(self, name: str) -> PackageFacts:
        clean, wanted = split_key(name.strip())
        if not _NAME.fullmatch(clean) or (wanted and not _VERSION.fullmatch(wanted)):
            return PackageFacts(clean, found=False)
        url = NPM_REGISTRY + urllib.parse.quote(clean, safe="@")
        try:
            status, body = self._fetch(url, None)
        except (OSError, ValueError) as exc:
            return PackageFacts(clean, found=False, error=f"npm unreachable: {exc}")
        if status == 404:
            return PackageFacts(clean, found=False)
        if status != 200:
            return PackageFacts(clean, found=False, error=f"npm returned HTTP {status}")
        try:
            doc = _obj(json.loads(body.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return PackageFacts(clean, found=False, error=f"npm sent unreadable JSON: {exc}")
        latest = str(_obj(doc.get("dist-tags")).get("latest") or "")
        versions = _obj(doc.get("versions"))
        version = wanted or latest
        if version not in versions:
            return PackageFacts(
                clean, found=False, latest=latest, error=f"npm has no version {version!r}"
            )
        manifest = _obj(versions[version])
        times = _obj(doc.get("time"))
        days: list[date] = [
            d
            for k, v in times.items()
            if k not in ("created", "modified") and (d := _day(v)) is not None
        ]
        scripts = _obj(manifest.get("scripts"))
        install_script = (
            any(k in scripts for k in _INSTALL_SCRIPTS)
            or manifest.get("gypfile") is True
            or manifest.get("hasInstallScript") is True
        )
        deprecated = manifest.get("deprecated")
        vulns, error = self._osv(clean, version)
        return PackageFacts(
            name=clean,
            found=True,
            latest=latest,
            last_release=max(days) if days else None,
            licence=_licence(manifest) if manifest.get("license") else _licence(doc),
            vulns=vulns,
            error=error,
            version=version,
            deprecated=deprecated.strip() if isinstance(deprecated, str) else "",
            install_script=install_script,
        )

    def _osv(self, name: str, version: str) -> tuple[tuple[str, ...], str]:
        query = {"package": {"name": name, "ecosystem": "npm"}, "version": version}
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


__all__ = ["NpmIndex", "split_key"]
