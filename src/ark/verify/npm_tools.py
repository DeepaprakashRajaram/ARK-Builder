"""Hash-checked npm tool tarballs: fetched on the host, unpacked offline in the sandbox (B4).

A pack's `tools-lock.json` lists each tool package with its exact version,
its tarball URL on `registry.npmjs.org` and its `sha512` integrity, as npm
records them. ARK downloads each tarball once into a cache, checks the
integrity every time it is used, and unpacks the tarballs in the sandbox
under `<guest_dir>/node_modules/<name>` with no network. No package script
ever runs.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import tarfile
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from ark.domain.intake import as_list, as_object
from ark.domain.ports import Sandbox
from ark.domain.values import Command, Exited

from .pack import PackError
from .wheelhouse import UrlOpener, _default_urlopen, read_capped  # pyright: ignore[reportPrivateUsage]

#: B12: the largest npm tarball ARK downloads.
MAX_TARBALL_BYTES = 256 * 1024 * 1024

REGISTRY_HOST = "registry.npmjs.org"
_NAME = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
_INTEGRITY = re.compile(r"^sha512-[A-Za-z0-9+/]{86}==$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class NpmTool:
    name: str
    version: str
    tarball: str
    integrity: str

    @property
    def file_name(self) -> str:
        return f"{self.name.replace('@', '').replace('/', '__')}-{self.version}.tgz"


def default_cache_dir() -> Path:
    """`~/.ark/npm-tools`: the hash-checked tool tarballs, beside the wheelhouse."""
    return Path.home() / ".ark" / "npm-tools"


def parse_tools_lock(path: Path) -> tuple[NpmTool, ...]:
    """Read and check a pack's npm tools lock."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PackError(f"cannot read npm tools lock {path}: {exc}") from exc
    top = as_object(raw)
    entries = as_list(top.get("packages")) if top is not None else None
    if entries is None:
        raise PackError(f"{path}: expected an object with a 'packages' list")
    tools: list[NpmTool] = []
    for item in entries:
        entry = as_object(item)
        if entry is None:
            raise PackError(f"{path}: each package must be an object")
        fields = {k: entry.get(k) for k in ("name", "version", "tarball", "integrity")}
        if not all(isinstance(v, str) for v in fields.values()):
            raise PackError(f"{path}: each package needs name, version, tarball and integrity")
        tool = NpmTool(**{k: str(v) for k, v in fields.items()})
        if not _NAME.match(tool.name) or not _VERSION.match(tool.version):
            raise PackError(f"{path}: bad package name or version: {tool.name}@{tool.version}")
        url = urllib.parse.urlparse(tool.tarball)
        if url.scheme != "https" or url.hostname != REGISTRY_HOST:
            raise PackError(f"{path}: {tool.name} must come from https://{REGISTRY_HOST}")
        if not _INTEGRITY.match(tool.integrity):
            raise PackError(f"{path}: {tool.name} needs a sha512 integrity")
        tools.append(tool)
    names = [t.name for t in tools]
    if len(set(names)) != len(names):
        raise PackError(f"{path}: a package is listed twice")
    return tuple(tools)


def integrity_of(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def fetch_npm_tools(
    lock: Path,
    cache_dir: Path,
    *,
    url_opener: UrlOpener = _default_urlopen,
    timeout_s: float = 120.0,
) -> tuple[tuple[NpmTool, Path], ...]:
    """Each locked tool's tarball in `cache_dir`, downloaded if missing, integrity-checked."""
    return fetch_tarballs(
        parse_tools_lock(lock), cache_dir, url_opener=url_opener, timeout_s=timeout_s
    )


def fetch_tarballs(
    tools: Sequence[NpmTool],
    cache_dir: Path,
    *,
    url_opener: UrlOpener = _default_urlopen,
    timeout_s: float = 120.0,
) -> tuple[tuple[NpmTool, Path], ...]:
    """Each tarball in `cache_dir`, downloaded if missing; the integrity is checked every time.

    Every URL must be https on the npm registry: the caller's lock was checked,
    and this checks again so no other host is ever contacted.
    """
    import urllib.request

    cache_dir.mkdir(parents=True, exist_ok=True)
    out: list[tuple[NpmTool, Path]] = []
    for tool in tools:
        url = urlparse(tool.tarball)
        if url.scheme != "https" or url.hostname != REGISTRY_HOST:
            raise PackError(f"{tool.name} must come from https://{REGISTRY_HOST}")
        if not _INTEGRITY.match(tool.integrity):
            raise PackError(f"{tool.name} needs a sha512 integrity")
        dest = cache_dir / tool.file_name
        if dest.is_file():
            if integrity_of(dest.read_bytes()) != tool.integrity:
                dest.unlink(missing_ok=True)
                raise PackError(f"cached {dest.name} does not match its locked integrity")
            out.append((tool, dest))
            continue
        req = urllib.request.Request(tool.tarball)  # noqa: S310 (https and host checked)
        with url_opener(req, timeout_s) as resp:
            data = read_capped(resp, MAX_TARBALL_BYTES, f"{tool.name}@{tool.version}")
        if integrity_of(data) != tool.integrity:
            raise PackError(
                f"{tool.name}@{tool.version}: the download does not match its integrity"
            )
        part = dest.with_suffix(".part")
        part.write_bytes(data)
        part.replace(dest)
        out.append((tool, dest))
    return tuple(out)


_UNPACK = r"""
import json, os, sys, tarfile
staging, target, listing = sys.argv[1], sys.argv[2], sys.argv[3]
for name, file in json.loads(open(listing).read()):
    dest = os.path.join(target, "node_modules", *name.split("/"))
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(os.path.join(staging, file), "r:gz") as tf:
        members = []
        for m in tf.getmembers():
            parts = m.name.split("/", 1)
            if len(parts) < 2 or not parts[1] or m.issym() or m.islnk():
                continue
            m.name = parts[1]
            members.append(m)
        # The "data" filter refuses links and paths outside `dest`, and keeps exec bits.
        tf.extractall(dest, members=members, filter="data")
"""


def deliver_npm_tools(
    tools: tuple[tuple[NpmTool, Path], ...], sandbox: Sandbox, guest_dir: str
) -> None:
    """Unpack the tool tarballs under `guest_dir/node_modules`, outside /workspace."""
    listing = [(tool.name, path.name) for tool, path in tools]
    unpack_tarballs(listing, [p for _, p in tools], sandbox, guest_dir, clear=guest_dir)


def unpack_tarballs(
    listing: Sequence[tuple[str, str]],
    tarballs: Sequence[Path],
    sandbox: Sandbox,
    target: str,
    *,
    clear: str,
) -> None:
    """Unpack each `(path under node_modules, tarball file name)` into `target/node_modules`.

    `clear` is removed first and made again, so nothing left from before stays.
    """
    staging = ".ark-npm-staging.tmp"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in [
            *((f"{staging}/{p.name}", p.read_bytes()) for p in dict.fromkeys(tarballs)),
            (f"{staging}/listing.json", json.dumps(list(listing)).encode("utf-8")),
            (f"{staging}/unpack.py", _UNPACK.encode("utf-8")),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    src = f"/workspace/{staging}"
    script = (
        f'rm -rf "{clear}" && mkdir -p "{clear}" && '
        f'python3 -I "{src}/unpack.py" "{src}" "{target}" "{src}/listing.json"; '
        f'code=$?; rm -rf "{src}"; exit $code'
    )
    res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=300))
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"failed to unpack the npm packages into {target!r}: {res}")


__all__ = [
    "REGISTRY_HOST",
    "NpmTool",
    "default_cache_dir",
    "deliver_npm_tools",
    "fetch_npm_tools",
    "fetch_tarballs",
    "integrity_of",
    "parse_tools_lock",
    "unpack_tarballs",
]
