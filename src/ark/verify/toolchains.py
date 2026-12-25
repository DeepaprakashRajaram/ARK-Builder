"""Vendor toolchain archives, pinned by SHA-256 and unpacked offline (B9: Go, Rust, OpenTofu).

A pack lists each toolchain as one archive from the vendor's own download host
(`[[toolchains]]` in pack.toml: name, url, sha256, guest_dir). ARK downloads it
once into `~/.ark/toolchains`, checks the SHA-256 every time it is used, and
unpacks it in the sandbox with no network, under `guest_dir`, with Python's
`data` filter (no links out of the folder, no special files). A zip (B9d:
OpenTofu's providers) is unpacked by `zipfile`, refusing any name that would
land outside the folder, and keeps only the owner's execute bit.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import lzma
import tarfile
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from ark.domain.ports import Sandbox
from ark.domain.values import Command, Exited

from .pack import ARCHIVE_SUFFIXES, HOSTS, PackError, ToolArchive, check_archive
from .wheelhouse import UrlOpener, read_capped
from .wheelhouse import _default_urlopen as default_urlopen  # pyright: ignore[reportPrivateUsage]

#: B12: the largest archive ARK downloads (OpenTofu's AWS provider is 178 MB).
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024


def default_cache_dir() -> Path:
    return Path.home() / ".ark" / "toolchains"


def fetch_toolchain(
    tool: ToolArchive, cache_dir: Path, *, url_opener: UrlOpener = default_urlopen
) -> Path:
    """The archive in `cache_dir`, downloaded if missing; its SHA-256 is checked every time."""
    check_archive(tool)
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / tool.file_name
    if dest.is_file():
        if hashlib.sha256(dest.read_bytes()).hexdigest() != tool.sha256:
            dest.unlink(missing_ok=True)
            raise PackError(f"cached {dest.name} does not match its locked sha256")
        return dest
    req = urllib.request.Request(tool.url)  # noqa: S310 (https and host checked)
    with url_opener(req, 600.0) as resp:
        data = read_capped(resp, MAX_ARCHIVE_BYTES, tool.name)
    if hashlib.sha256(data).hexdigest() != tool.sha256:
        raise PackError(f"{tool.name}: the download does not match its sha256")
    part = dest.with_suffix(".part")
    part.write_bytes(data)
    part.replace(dest)
    return dest


_UNPACK = r"""
import os, sys, tarfile, zipfile
archive, target, strip = sys.argv[1], sys.argv[2], int(sys.argv[3])
if archive.endswith(".zip"):
    root = os.path.realpath(target)
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            parts = info.filename.split("/")[strip:]
            if not parts or not parts[0] or info.is_dir():
                continue
            out = os.path.realpath(os.path.join(root, *parts))
            if os.path.isabs("/".join(parts)) or not out.startswith(root + os.sep):
                sys.exit(f"refused {info.filename!r}: outside the target folder")
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                dst.write(src.read())
            os.chmod(out, 0o755 if (info.external_attr >> 16) & 0o100 else 0o644)
    sys.exit(0)
with tarfile.open(archive, "r:*") as tf:
    members = []
    for m in tf.getmembers():
        parts = m.name.split("/")[strip:]
        if not parts or not parts[0]:
            continue
        m.name = "/".join(parts)
        if m.islnk():
            m.linkname = "/".join(m.linkname.split("/")[strip:])
        members.append(m)
    # The "data" filter refuses absolute paths, links out of `target` and devices.
    tf.extractall(target, members=members, filter="data")
"""


def plain_tar(archive: Path) -> Path:
    """A `.tar.gz`/`.tar.xz` archive (already hash-checked) as a cached plain `.tar`.

    Decompressing in the sandbox took most of a toolchain's delivery (about 18 s
    for Rust's components). The host decompresses each archive once; the plain
    tar's own SHA-256 is kept beside it and checked every time it is used, and a
    copy that does not match is made again from the checked archive.
    """
    suffix = next((x for x in (".tar.gz", ".tar.xz") if archive.name.endswith(x)), "")
    if not suffix:
        return archive
    plain = archive.with_name(archive.name.removesuffix(suffix) + ".tar")
    sidecar = plain.with_name(plain.name + ".sha256")
    if plain.is_file() and sidecar.is_file():
        if _sha256_file(plain) == sidecar.read_text(encoding="utf-8").strip():
            return plain
    part = plain.with_name(plain.name + ".part")
    digest = hashlib.sha256()
    opened = gzip.open(archive, "rb") if suffix == ".tar.gz" else lzma.open(archive, "rb")
    with opened as src, part.open("wb") as dst:
        while chunk := src.read(1024 * 1024):
            digest.update(chunk)
            dst.write(chunk)
    part.replace(plain)
    sidecar.write_text(digest.hexdigest() + "\n", encoding="utf-8")
    return plain


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def deliver_toolchains(tools: Sequence[tuple[ToolArchive, Path]], sandbox: Sandbox) -> None:
    """Unpack each checked archive under its `guest_dir`, offline, in one delivery.

    Several archives may share one folder (Rust's rustc, cargo and rust-std):
    the folder is emptied once, before the first of them. Every archive goes in
    one put and is unpacked by one command, since each sandbox call costs about
    half a second; the first archive that fails stops the rest.
    """
    if not tools:
        return
    staging = ".ark-toolchains.tmp"
    src = f"/workspace/{staging}"
    cleared: set[str] = set()
    steps: list[str] = []
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        files: list[tuple[str, bytes]] = [(f"{staging}/unpack.py", _UNPACK.encode("utf-8"))]
        for n, (tool, checked) in enumerate(tools):
            path = plain_tar(checked)  # decompressed once on the host, not in every sandbox
            suffix = next(s for s in (*ARCHIVE_SUFFIXES, ".tar") if path.name.endswith(s))
            archive = f"{n}-{tool.name}{suffix}"
            files.append((f"{staging}/{archive}", path.read_bytes()))
            clear = "" if tool.guest_dir in cleared else f'rm -rf "{tool.guest_dir}" && '
            cleared.add(tool.guest_dir)
            steps.append(
                f'{clear}mkdir -p "{tool.guest_dir}" && '
                f'python3 -I "{src}/unpack.py" "{src}/{archive}" "{tool.guest_dir}" {tool.strip} '
                f'|| {{ echo "failed to unpack {tool.name} into {tool.guest_dir}" >&2; exit 1; }}'
            )
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    script = f'( {" && ".join(steps)} ); code=$?; rm -rf "{src}"; exit $code'
    res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=600))
    if not isinstance(res, Exited) or res.code != 0:
        names = ", ".join(t.name for t, _ in tools)
        raise PackError(f"failed to unpack the toolchains ({names}): {res}")


__all__ = [
    "HOSTS",
    "ToolArchive",
    "check_archive",
    "default_cache_dir",
    "deliver_toolchains",
    "fetch_toolchain",
    "plain_tar",
]
