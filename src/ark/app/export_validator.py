"""In-memory export archive validator producing `ValidatedTree` (ARCHITECTURE §8.3, SEC-07)."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Collection

from ark.domain.errors import ExportRefused
from ark.domain.export_rules import MAX_VIOLATIONS, ExportTreeTracker, validate_export_path
from ark.domain.values import ExportLimits, UntrustedArchive, ValidatedTree

_COMPRESSED_MAGICS: tuple[bytes, ...] = (
    b"\x1f\x8b",  # gzip
    b"BZh",  # bzip2
    b"\xfd7zXZ\x00",  # xz
    b"\x28\xb5\x2f\xfd",  # zstd
    b"PK\x03\x04",  # zip
)
_ZERO_BLOCK = b"\x00" * 512


def _verify_tar_blocks(raw: bytes) -> None:
    """Require valid 512-byte headers, complete data, and zero-only EOF blocks (G4)."""
    if len(raw) < 1024 or len(raw) % 512 != 0:
        raise ExportRefused("truncated or misaligned tar archive")
    pos = 0
    found_eof = False
    while pos + 512 <= len(raw):
        block = raw[pos : pos + 512]
        if block == _ZERO_BLOCK:
            if pos + 1024 > len(raw) or any(raw[pos:]):
                raise ExportRefused("missing end-of-archive block or trailing non-zero data")
            found_eof = True
            break
        info = tarfile.TarInfo.frombuf(block, encoding="utf-8", errors="surrogateescape")
        pos += 512
        data_len = ((info.size + 511) // 512) * 512
        if pos + data_len > len(raw):
            raise ExportRefused("truncated tar member data")
        pos += data_len
    if not found_eof:
        raise ExportRefused("truncated tar archive: missing end-of-archive blocks")


def _is_sparse_member(member: tarfile.TarInfo) -> bool:
    return bool(
        member.issparse()
        or member.type == tarfile.GNUTYPE_SPARSE
        or any(k.startswith("GNU.sparse.") for k in member.pax_headers)
    )


def _is_top_level_ark_output(rel: str) -> bool:
    head = rel.split("/", 1)[0].casefold()
    return head == ".ark-output"


def validate_export(
    archive: UntrustedArchive,
    limits: ExportLimits | None = None,
) -> ValidatedTree:
    """Validate an untrusted tar archive in memory and return `ValidatedTree`.

    Raises `ExportRefused` naming up to 50 violations if any rule fails.
    Never extracts to disk.
    """
    active_limits = limits or ExportLimits()
    raw = archive.data
    for magic in _COMPRESSED_MAGICS:
        if raw.startswith(magic):
            raise ExportRefused("compressed or non-tar archive is not allowed")

    violations: list[str] = []
    tracker = ExportTreeTracker(active_limits)

    try:
        _verify_tar_blocks(raw)
        with tarfile.open(
            fileobj=io.BytesIO(raw),
            mode="r:",
            encoding="utf-8",
            errors="surrogateescape",
        ) as tf:
            for member in tf.getmembers():
                if len(violations) >= MAX_VIOLATIONS:
                    break
                if member.issym() or member.islnk():
                    violations.append(f"links not allowed: {member.name!r}")
                    continue
                if member.ischr() or member.isblk() or member.isfifo():
                    violations.append(f"special file not allowed: {member.name!r}")
                    continue
                if _is_sparse_member(member):
                    violations.append(f"sparse file not allowed: {member.name!r}")
                    continue
                if not member.isdir() and not member.isreg():
                    violations.append(f"unsupported archive entry type: {member.name!r}")
                    continue

                rel, path_errs = validate_export_path(member.name, is_dir=member.isdir())
                violations.extend(path_errs)
                if rel is None or _is_top_level_ark_output(rel):
                    continue

                if member.isdir():
                    violations.extend(tracker.add_dir(rel))
                    continue

                extracted = tf.extractfile(member)
                data = extracted.read() if extracted is not None else b""
                violations.extend(tracker.add_file(rel, data))
    except (tarfile.TarError, ValueError, EOFError, OSError) as exc:
        raise ExportRefused(f"invalid or compressed tar archive: {exc}") from exc

    if violations:
        raise ExportRefused("; ".join(violations[:MAX_VIOLATIONS]))

    return ValidatedTree(files=tracker.files)


def without_generated(
    tree: ValidatedTree,
    *,
    dirs: Collection[str],
    suffixes: tuple[str, ...],
) -> ValidatedTree:
    """Return `tree` without files under any folder named in `dirs` or ending in `suffixes`.

    Only narrows an already validated tree, so the result stays validated.
    """
    kept = {
        path: data
        for path, data in tree.files.items()
        if not set(path.split("/")[:-1]) & set(dirs) and not path.endswith(suffixes)
    }
    return ValidatedTree(files=kept)
