"""Host-side hash-checked wheelhouse cache and offline sandbox delivery (S3.1).

Stdlib-only: fetches wheels listed in a pack's hash-pinned `tools-requirements.txt`
once into `.ark/wheelhouse/`, verifies SHA-256 on every file (deleting and raising
on mismatch), and delivers them outside `/workspace` so sandbox installs run
100% `Offline()`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from ark.domain.ports import Sandbox
from ark.domain.values import Command, Exited

from .pack import PackError, StackPack

_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)")
_HASH_RE = re.compile(r"--hash=sha256:([0-9a-fA-F]{64})")
_CHUNK_BYTES = 1024 * 1024


class _RespLike(Protocol):
    def read(self, n: int = -1) -> bytes: ...
    def __enter__(self) -> _RespLike: ...
    def __exit__(self, *args: object) -> object: ...


UrlOpener = Callable[[urllib.request.Request, float], _RespLike]

#: B12: the most ARK reads from one answer: a download never fills the host's memory.
MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_WHEEL_BYTES = 1024 * 1024 * 1024


def read_capped(resp: _RespLike, limit: int, what: str) -> bytes:
    """At most `limit` bytes from `resp`; more is refused before it is all read.

    A buffered HTTP read of n bytes returns fewer only at the end, so a short
    read ends the download.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(_CHUNK_BYTES)
        total += len(chunk)
        if total > limit:
            raise PackError(f"{what} is larger than {limit} bytes; refused")
        chunks.append(chunk)
        if len(chunk) < _CHUNK_BYTES:
            return b"".join(chunks)


def _default_urlopen(req: urllib.request.Request, timeout_s: float) -> _RespLike:
    if not req.full_url.startswith("https://"):
        raise PackError(f"wheelhouse only permits https:// URLs: {req.full_url!r}")
    return cast(_RespLike, urllib.request.urlopen(req, timeout=timeout_s))  # noqa: S310


@dataclass(frozen=True)
class PinnedWheel:
    """One `name==version` entry pinned by SHA-256 in `tools-requirements.txt`."""

    name: str
    version: str
    sha256: str


def sha256_file(path: Path) -> str:
    """Return lowercase hex SHA-256 digest of `path`."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def parse_tools_lockfile(lockfile: Path) -> tuple[PinnedWheel, ...]:
    """Parse `name==version` + `--hash=sha256:<hex>` entries from a lockfile."""
    if not lockfile.is_file():
        raise PackError(f"tools lockfile not found: {lockfile}")
    entries: list[PinnedWheel] = []
    text = lockfile.read_text(encoding="utf-8")
    # Join backslash-continued lines cleanly.
    logical_lines: list[str] = []
    buf = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
        else:
            buf += stripped
            logical_lines.append(buf.strip())
            buf = ""
    if buf.strip():
        logical_lines.append(buf.strip())

    for line in logical_lines:
        m_pin = _PIN_RE.match(line)
        m_hash = _HASH_RE.search(line)
        if not m_pin or not m_hash:
            raise PackError(f"lockfile entry must pin exact version and sha256 hash: {line!r}")
        entries.append(
            PinnedWheel(
                name=m_pin.group(1),
                version=m_pin.group(2),
                sha256=m_hash.group(1).lower(),
            )
        )
    if not entries:
        raise PackError(f"tools lockfile is empty: {lockfile}")
    return tuple(entries)


def _lookup_wheel_url(
    pin: PinnedWheel,
    *,
    url_opener: UrlOpener,
    timeout_s: float,
) -> tuple[str, str]:
    api_url = f"https://pypi.org/pypi/{pin.name}/{pin.version}/json"
    req = urllib.request.Request(api_url, headers={"Accept": "application/json"})
    with url_opener(req, timeout_s) as resp:
        data = json.loads(read_capped(resp, MAX_JSON_BYTES, api_url).decode("utf-8"))
    for info in cast(list[dict[str, object]], data.get("urls", [])):
        if info.get("packagetype") != "bdist_wheel":
            continue
        digests = cast(dict[str, object], info.get("digests", {}))
        digest = str(digests.get("sha256", "")).lower()
        if digest == pin.sha256:
            filename = str(info["filename"])
            if (
                not filename
                or not filename.endswith(".whl")
                or "/" in filename
                or "\\" in filename
                or ".." in filename
            ):
                raise PackError(f"unsafe wheel filename from PyPI: {filename!r}")
            return filename, str(info["url"])
    raise PackError(
        f"no wheel matching sha256 {pin.sha256} found on PyPI for {pin.name}=={pin.version}"
    )


def _download_with_resume(
    url: str,
    dest: Path,
    expected_sha256: str,
    *,
    url_opener: UrlOpener,
    retries: int,
    timeout_s: float,
) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    last_err: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            existing = part.stat().st_size if part.is_file() else 0
            headers: dict[str, str] = {}
            mode = "wb"
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"
                mode = "ab"
            if not url.startswith("https://"):
                raise PackError(f"wheelhouse only permits https:// URLs: {url!r}")
            req = urllib.request.Request(url, headers=headers)  # noqa: S310
            with url_opener(req, timeout_s) as resp, part.open(mode) as out:
                written = existing
                while chunk := resp.read(_CHUNK_BYTES):
                    written += len(chunk)
                    if written > MAX_WHEEL_BYTES:
                        out.close()
                        part.unlink(missing_ok=True)
                        raise PackError(f"{dest.name} is larger than {MAX_WHEEL_BYTES} bytes")
                    out.write(chunk)
            actual = sha256_file(part)
            if actual != expected_sha256:
                part.unlink(missing_ok=True)
                raise PackError(
                    f"sha256 mismatch for {dest.name}: expected {expected_sha256}, got {actual}"
                )
            part.replace(dest)
            return
        except PackError:
            # Never retry a hash mismatch; file is already deleted.
            raise
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_err = exc
            if attempt >= retries:
                break
    raise PackError(f"failed to download {dest.name} after {retries} attempts: {last_err}")


def fetch_wheelhouse(
    lockfile: Path,
    wheelhouse_dir: Path,
    *,
    url_opener: UrlOpener = _default_urlopen,
    retries: int = 3,
    timeout_s: float = 120.0,
) -> tuple[Path, ...]:
    """Ensure all pinned wheels exist in `wheelhouse_dir` with verified SHA-256."""
    pins = parse_tools_lockfile(lockfile)
    wheelhouse_dir.mkdir(parents=True, exist_ok=True)
    cached_by_hash: dict[str, Path] = {}
    for whl in sorted(wheelhouse_dir.glob("*.whl")):
        cached_by_hash[sha256_file(whl)] = whl

    result: list[Path] = []
    for pin in pins:
        existing = cached_by_hash.get(pin.sha256)
        if existing is not None:
            actual = sha256_file(existing)
            if actual != pin.sha256:
                existing.unlink(missing_ok=True)
                raise PackError(
                    f"cached wheel hash mismatch for {existing.name}: "
                    f"expected {pin.sha256}, got {actual}"
                )
            result.append(existing)
            continue

        filename, url = _lookup_wheel_url(pin, url_opener=url_opener, timeout_s=timeout_s)
        dest = wheelhouse_dir / filename
        if dest.is_file():
            actual = sha256_file(dest)
            if actual != pin.sha256:
                dest.unlink(missing_ok=True)
                raise PackError(
                    f"cached wheel hash mismatch for {dest.name}: "
                    f"expected {pin.sha256}, got {actual}"
                )
            result.append(dest)
            continue

        _download_with_resume(
            url,
            dest,
            pin.sha256,
            url_opener=url_opener,
            retries=retries,
            timeout_s=timeout_s,
        )
        result.append(dest)
    return tuple(result)


#: Delivered beside the wheels: installs them as `pip install --no-index --require-hashes
#: --only-binary=:all: --no-deps --target` does, without pip's start-up (5-8 s).
INSTALLER_NAME = "ark_install.py"
_INSTALLER = r"""
import hashlib, os, re, shutil, sys, zipfile


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


req, wheels, target = sys.argv[1:4]
pins = {}
text = open(req, encoding="utf-8").read().replace("\\\n", " ")
for raw in text.splitlines():
    line = raw.split("#", 1)[0].strip()
    if not line:
        continue
    m = re.match(r"([A-Za-z0-9_.-]+)==(\S+)", line)
    hashes = {h.lower() for h in re.findall(r"--hash=sha256:([0-9a-fA-F]{64})", line)}
    if m is None or not hashes:
        sys.exit(f"every requirement needs ==VERSION and --hash: {line!r}")
    pins[norm(m.group(1))] = (m.group(2), hashes)
here = {f"cp{sys.version_info[0]}{sys.version_info[1]}", "py3", f"py{sys.version_info[0]}"}
found = {}
for name in sorted(os.listdir(wheels)):
    if not name.endswith(".whl"):
        continue
    parts = name[:-4].split("-")
    if len(parts) < 5:
        continue
    dist, version, pythons = norm(parts[0]), parts[1], set(parts[-3].split("."))
    if dist not in pins or pins[dist][0] != version or not pythons & here:
        continue
    path = os.path.join(wheels, name)
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    if digest in pins[dist][1]:
        found[dist] = path
missing = sorted(set(pins) - set(found))
if missing:
    sys.exit(f"no wheel with a matching hash for: {', '.join(missing)}")
root = os.path.realpath(target)
os.makedirs(root, exist_ok=True)
for dist, path in sorted(found.items()):
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/")
            if parts[0].endswith(".data") and len(parts) > 2:
                if parts[1] == "scripts":
                    rel = ["bin", *parts[2:]]
                elif parts[1] in ("purelib", "platlib"):
                    rel = parts[2:]
                else:
                    continue
            else:
                rel = parts
            out = os.path.realpath(os.path.join(root, *rel))
            if not out.startswith(root + os.sep):
                sys.exit(f"{info.filename}: outside the target folder")
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if rel[0] == "bin" or (info.external_attr >> 16) & 0o111:
                os.chmod(out, 0o755)
print(f"installed {len(found)} wheels into {target}")
"""


def deliver_tools(pack: StackPack, wheels: tuple[Path, ...], sandbox: Sandbox) -> None:
    """The tool lockfile, the wheels and ARK's installer, in one put and one command.

    The same as `deliver_tools_lockfile` and then `deliver_tools_wheelhouse`, with
    two sandbox calls fewer (about a second).
    """
    if pack.tools_requirements_path is None:
        return
    if not pack.tools_guest_wheels_dir:
        raise PackError("pack.tools_guest_wheels_dir is not configured")
    staging = ".ark-tools-staging.tmp"
    files = [(f"{staging}/requirements.txt", pack.tools_requirements_path.read_bytes())]
    files += [(f"{staging}/wheels/{whl.name}", whl.read_bytes()) for whl in wheels]
    files.append((f"{staging}/wheels/{INSTALLER_NAME}", _INSTALLER.encode("utf-8")))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    target = pack.tools_guest_wheels_dir
    src = f"/workspace/{staging}"
    script = (
        f'mv "{src}/requirements.txt" "{pack.tools_guest_requirements}" && '
        f'rm -rf "{target}" && mv "{src}/wheels" "{target}"; code=$?; rm -rf "{src}"; exit $code'
    )
    res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=60))
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"failed to deliver the tools to {target!r}: {res}")


def deliver_tools_wheelhouse(
    pack: StackPack,
    wheels: tuple[Path, ...],
    sandbox: Sandbox,
) -> None:
    """Deliver cached wheels outside `/workspace` to `pack.tools_guest_wheels_dir`."""
    if not pack.tools_guest_wheels_dir:
        raise PackError("pack.tools_guest_wheels_dir is not configured")
    staging_dir = ".ark-wheels-staging.tmp"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        files = [(whl.name, whl.read_bytes()) for whl in wheels]
        files.append((INSTALLER_NAME, _INSTALLER.encode("utf-8")))
        for name, data in files:
            info = tarfile.TarInfo(name=f"{staging_dir}/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    target = pack.tools_guest_wheels_dir
    res = sandbox.exec(
        Command(
            argv=(
                "sh",
                "-c",
                f'rm -rf "{target}" && mv "/workspace/{staging_dir}" "{target}"',
            ),
            timeout_s=60,
        )
    )
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"failed to move wheelhouse to {target!r}: {res}")


__all__ = [
    "PinnedWheel",
    "UrlOpener",
    "deliver_tools",
    "deliver_tools_wheelhouse",
    "fetch_wheelhouse",
    "parse_tools_lockfile",
    "read_capped",
    "sha256_file",
]
