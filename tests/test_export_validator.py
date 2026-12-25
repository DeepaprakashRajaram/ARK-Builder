"""Tests for `ark.domain.export_rules` and `ark.app.export_validator` (SEC-07)."""

from __future__ import annotations

import ast
import io
import random
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, cast

import pytest

from ark.app.export_validator import validate_export
from ark.domain.errors import ExportRefused
from ark.domain.export_rules import MAX_VIOLATIONS, validate_export_path
from ark.domain.values import ExportLimits, UntrustedArchive, ValidatedTree

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"


def _build_tar(
    entries: Sequence[tuple[str | bytes, bytes, bytes, dict[str, str] | None]],
    *,
    mode: Literal["w", "w:gz", "w:bz2", "w:xz"] = "w",
) -> bytes:
    buf = io.BytesIO()
    opener = tarfile.open(
        fileobj=buf,
        mode=cast(Literal["w"], mode),
        encoding="utf-8",
        errors="surrogateescape",
    )
    with opener as tf:
        for raw_name, content, mtype, pax in entries:
            name = (
                raw_name.decode("utf-8", errors="surrogateescape")
                if isinstance(raw_name, bytes)
                else raw_name
            )
            info = tarfile.TarInfo(name=name)
            info.type = mtype
            if mtype == tarfile.REGTYPE:
                info.size = len(content)
            if mtype in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                info.linkname = "target"
            if pax:
                info.pax_headers = pax
            tf.addfile(info, io.BytesIO(content) if mtype == tarfile.REGTYPE else None)
    return buf.getvalue()


def test_valid_export_round_trip_and_no_disk_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    raw = _build_tar(
        [
            ("./", b"", tarfile.DIRTYPE, None),
            ("./src/", b"", tarfile.DIRTYPE, None),
            ("./src/app.py", b"print('hi')\n", tarfile.REGTYPE, None),
            ("README.md", b"# Hello\n", tarfile.REGTYPE, None),
        ]
    )
    tree = validate_export(UntrustedArchive(raw))
    assert isinstance(tree, ValidatedTree)
    assert dict(tree.files) == {"src/app.py": b"print('hi')\n", "README.md": b"# Hello\n"}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "payload",
    [
        _build_tar([("a.txt", b"1", tarfile.REGTYPE, None)], mode="w:gz"),
        _build_tar([("a.txt", b"1", tarfile.REGTYPE, None)], mode="w:bz2"),
        _build_tar([("a.txt", b"1", tarfile.REGTYPE, None)], mode="w:xz"),
        b"\x28\xb5\x2f\xfd" + b"\x00" * 64,
        b"PK\x03\x04" + b"\x00" * 64,
        b"not-a-tar-at-all",
    ],
)
def test_rejects_compressed_and_invalid_tar(payload: bytes) -> None:
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(payload))


@pytest.mark.parametrize(
    ("name", "mtype", "pax"),
    [
        ("sym", tarfile.SYMTYPE, None),
        ("hard", tarfile.LNKTYPE, None),
        ("chrdev", tarfile.CHRTYPE, None),
        ("blkdev", tarfile.BLKTYPE, None),
        ("fifo", tarfile.FIFOTYPE, None),
        ("sparse1", tarfile.GNUTYPE_SPARSE, None),
        ("sparse2", tarfile.REGTYPE, {"GNU.sparse.size": "100"}),
        ("dumpdir", b"D", None),
    ],
)
def test_rejects_non_regular_and_sparse_members(
    name: str, mtype: bytes, pax: dict[str, str] | None
) -> None:
    raw = _build_tar([(name, b"x", mtype, pax)])
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw))


@pytest.mark.parametrize(
    "bad_name",
    [
        ".git/config",
        "sub/.GIT/HEAD",
        ".GitModules",
        "pkg/.gitattributes",
        ".git.",
        ".git ",
        "GIT~1",
        "sub/git~12",
        ".git::$INDEX_ALLOCATION",
        ".\u200bgit/config",
        "con",
        "con.txt",
        "PRN.md",
        "aux",
        "nul.py",
        "COM1",
        "COM\u00b9.txt",
        "LPT\u00b2",
        "a\\b.txt",
        "bad\x01name.txt",
        "bad\x7fname.txt",
        "bidi\u202ename.txt",
        b"bad\xffutf8.txt",
        "/abs/path.txt",
        "C:drive.txt",
        "file:ads",
        "../escape.txt",
        "a//b.txt",
        "trailing_dot.",
        "trailing_space ",
        "a?b.txt",
        "x*.py",
        "p|q",
        "a<b",
        "a>b",
        'a"b',
        "con .txt",
        "CONIN$",
        "conout$.txt",
        "NAME~1.TXT",
        "",
        ".",
        "a" * 101 + ".txt",
        "/".join(["d" * 40] * 5) + "/file.txt",
    ],
)
def test_rejects_unsafe_and_reserved_paths(bad_name: str | bytes) -> None:
    raw = _build_tar([(bad_name, b"x", tarfile.REGTYPE, None)])
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw))


def test_rejects_root_dir_with_bad_prefix_and_bad_dir_names() -> None:
    raw_bad_dir = _build_tar([("CON/", b"", tarfile.DIRTYPE, None)])
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw_bad_dir))

    raw_abs_root = _build_tar([("/abs/", b"", tarfile.DIRTYPE, None)])
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw_abs_root))


def test_rejects_collisions_duplicates_and_unicode_case_at_every_level() -> None:
    # Duplicate file
    with pytest.raises(ExportRefused, match="duplicate"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [("a.txt", b"1", tarfile.REGTYPE, None), ("a.txt", b"2", tarfile.REGTYPE, None)]
                )
            )
        )
    # File vs dir and dir vs file
    with pytest.raises(ExportRefused, match="collides"):
        validate_export(
            UntrustedArchive(
                _build_tar([("a", b"1", tarfile.REGTYPE, None), ("a/", b"", tarfile.DIRTYPE, None)])
            )
        )
    with pytest.raises(ExportRefused, match="collides"):
        validate_export(
            UntrustedArchive(
                _build_tar([("a/", b"", tarfile.DIRTYPE, None), ("a", b"1", tarfile.REGTYPE, None)])
            )
        )
    # Ancestor is a file (file then child, and dir whose parent is a file)
    with pytest.raises(ExportRefused, match="parent path is a file"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [("a", b"1", tarfile.REGTYPE, None), ("a/b.txt", b"2", tarfile.REGTYPE, None)]
                )
            )
        )
    with pytest.raises(ExportRefused, match="parent path is a file"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [("a", b"1", tarfile.REGTYPE, None), ("a/sub/", b"", tarfile.DIRTYPE, None)]
                )
            )
        )
    # Folder-level case collision
    with pytest.raises(ExportRefused, match="collision"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [
                        ("Dir/a.txt", b"1", tarfile.REGTYPE, None),
                        ("dir/b.txt", b"2", tarfile.REGTYPE, None),
                    ]
                )
            )
        )
    # Unicode NFC vs NFD and NFKC ligature collision
    with pytest.raises(ExportRefused, match="collision"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [
                        ("caf\u00e9.txt", b"1", tarfile.REGTYPE, None),
                        ("cafe\u0301.txt", b"2", tarfile.REGTYPE, None),
                    ]
                )
            )
        )
    with pytest.raises(ExportRefused, match="collision"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [
                        ("\ufb01le.txt", b"1", tarfile.REGTYPE, None),
                        ("file.txt", b"2", tarfile.REGTYPE, None),
                    ]
                )
            )
        )


def test_enforces_limits_and_caps_violations_at_50() -> None:
    limits = ExportLimits(max_files=2, max_file_bytes=4, max_total_bytes=6)
    with pytest.raises(ExportRefused, match="too many files"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [
                        ("a.txt", b"1", tarfile.REGTYPE, None),
                        ("b.txt", b"1", tarfile.REGTYPE, None),
                        ("c.txt", b"1", tarfile.REGTYPE, None),
                    ]
                )
            ),
            limits,
        )
    with pytest.raises(ExportRefused, match="max_file_bytes"):
        validate_export(
            UntrustedArchive(_build_tar([("big.txt", b"12345", tarfile.REGTYPE, None)])),
            limits,
        )
    with pytest.raises(ExportRefused, match="max_total_bytes"):
        validate_export(
            UntrustedArchive(
                _build_tar(
                    [
                        ("a.txt", b"1234", tarfile.REGTYPE, None),
                        ("b.txt", b"1234", tarfile.REGTYPE, None),
                    ]
                )
            ),
            limits,
        )

    # > 50 violations caps message at 50
    many_bad = [(f"con_{i}/../bad", b"x", tarfile.REGTYPE, None) for i in range(60)]
    with pytest.raises(ExportRefused) as exc_info:
        validate_export(UntrustedArchive(_build_tar(many_bad)))
    assert len(str(exc_info.value).split("; ")) <= MAX_VIOLATIONS


def test_only_export_validator_constructs_validated_tree_in_src() -> None:
    allowed = SRC_ROOT / "ark" / "app" / "export_validator.py"
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        if py_file == allowed:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if (isinstance(func, ast.Name) and func.id == "ValidatedTree") or (
                    isinstance(func, ast.Attribute) and func.attr == "ValidatedTree"
                ):
                    offenders.append(f"{py_file.relative_to(SRC_ROOT)}:{node.lineno}")
    assert offenders == []


def test_seeded_random_exports_always_refuse_or_produce_valid_tree() -> None:
    rng = random.Random(20261219)  # noqa: S311 - deterministic test fuzzing
    alphabet = ["a", "A", "b", ".", "/", "\\", ":", " ", "\u200b", "con", "git~1", "x"]
    limits = ExportLimits(max_files=5, max_file_bytes=32, max_total_bytes=64)
    for _ in range(150):
        entries: list[tuple[str | bytes, bytes, bytes, dict[str, str] | None]] = []
        for _ in range(rng.randint(0, 7)):
            name = "".join(rng.choices(alphabet, k=rng.randint(1, 10)))
            mtype = rng.choice([tarfile.REGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE])
            data = b"x" * rng.randint(0, 40)
            entries.append((name, data, mtype, None))
        raw = _build_tar(entries)
        try:
            tree = validate_export(UntrustedArchive(raw), limits)
        except ExportRefused:
            continue
        assert len(tree.files) <= limits.max_files
        assert sum(len(v) for v in tree.files.values()) <= limits.max_total_bytes
        for rel, content in tree.files.items():
            assert len(content) <= limits.max_file_bytes
            norm, errs = validate_export_path(rel, is_dir=False)
            assert errs == [] and norm == rel


def test_g4_rejects_tar_cut_at_every_512_step_and_damaged_headers() -> None:
    raw = _build_tar(
        [(f"f{i}.txt", f"payload-{i}".encode(), tarfile.REGTYPE, None) for i in range(5)]
    )
    # Cut at every 512-byte boundary before the two EOF zero blocks are complete
    eof_start = 5 * 2 * 512
    for cut in range(0, eof_start + 1024, 512):
        with pytest.raises(ExportRefused):
            validate_export(UntrustedArchive(raw[:cut]))
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw[:-1]))
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw[:eof_start]))

    # Truncated member data
    big_raw = _build_tar([("big.txt", b"x" * 600, tarfile.REGTYPE, None)])
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(big_raw[:1024]))

    # Non-zero trailing garbage after EOF blocks
    with pytest.raises(ExportRefused):
        validate_export(UntrustedArchive(raw + b"X" * 512))

    # Damage each 512-byte header block in turn
    for off in range(0, len(raw) - 1024, 512):
        if raw[off : off + 512] == b"\x00" * 512:
            continue
        # Only damage header blocks (every even block for small <512B files)
        if (off // 512) % 2 == 0:
            mutated = bytearray(raw)
            mutated[off] ^= 0xFF
            with pytest.raises(ExportRefused):
                validate_export(UntrustedArchive(bytes(mutated)))


def test_g5_every_accepted_name_writes_and_reads_on_windows_temp(tmp_path: Path) -> None:
    names = ["src/main.py", "README.md", "sub/a_b-c.txt", "pkg/con_ok.py", "dir/file~name.txt"]
    raw = _build_tar([(n, n.encode("utf-8"), tarfile.REGTYPE, None) for n in names])
    tree = validate_export(UntrustedArchive(raw))
    for rel, data in tree.files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        assert p.read_bytes() == data


def test_s23_drops_top_level_ark_output_dir_from_export() -> None:
    raw = _build_tar(
        [
            ("src/app.py", b"print('ok')\n", tarfile.REGTYPE, None),
            (".ark-output/", b"", tarfile.DIRTYPE, None),
            (".ark-output/saved.txt", b"saved tool output\n", tarfile.REGTYPE, None),
            (".ARK-OUTPUT/x.txt", b"upper\n", tarfile.REGTYPE, None),
        ]
    )
    tree = validate_export(UntrustedArchive(raw))
    assert dict(tree.files) == {"src/app.py": b"print('ok')\n"}


def test_s23_export_still_refuses_git_control_files() -> None:
    for bad in (".git/config", "sub/.git/HEAD", ".gitmodules", ".gitattributes"):
        raw = _build_tar([(bad, b"bad\n", tarfile.REGTYPE, None)])
        with pytest.raises(ExportRefused):
            validate_export(UntrustedArchive(raw))


def test_without_generated_only_narrows_the_tree() -> None:
    from ark.app.export_validator import without_generated

    files = {"src/a.py": b"x", "src/__pycache__/a.pyc": b"y", "b.pyo": b"z", "build/c.py": b"w"}
    tree = validate_export(
        UntrustedArchive(_build_tar([(n, d, tarfile.REGTYPE, None) for n, d in files.items()]))
    )
    narrowed = without_generated(tree, dirs={"__pycache__"}, suffixes=(".pyo",))
    assert isinstance(narrowed, ValidatedTree)
    assert sorted(narrowed.files) == ["build/c.py", "src/a.py"]
