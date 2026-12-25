"""Baseline smoke, import-boundary, and secret-scan tests for S0.1."""

from __future__ import annotations

import importlib
import subprocess
from pathlib import Path

from tools.check_imports import check_tree
from tools.secret_scan import scan_files


def _fake_openrouter() -> str:
    return "sk-or-" + "v1-" + "0123456789abcdef0123456789abcdef"


def _fake_google() -> str:
    return "AIza" + "SyDummyKeyForTest_0123456789abcdef0"


def _fake_openai_proj() -> str:
    return "sk-proj-" + "AbCd_EfGh-1234567890_ijkl"


def test_packages_importable() -> None:
    for mod in (
        "ark",
        "ark.domain",
        "ark.app",
        "ark.agent",
        "ark.verify",
        "ark.adapters",
        "ark.web",
        "ark.cli",
        "ark.cli.bootstrap",
    ):
        assert importlib.import_module(mod) is not None


def test_import_boundary_rejects_forbidden_import(tmp_path: Path) -> None:
    domain_dir = tmp_path / "src" / "ark" / "domain"
    domain_dir.mkdir(parents=True)
    (domain_dir / "__init__.py").write_text("", encoding="utf-8")
    (domain_dir / "bad.py").write_text("import ark.app\n", encoding="utf-8")

    violations = check_tree(tmp_path)
    assert len(violations) == 1
    assert "domain" in violations[0]
    assert "ark.app" in violations[0]


def test_import_boundary_relative_from_dotdot_app_import_x(tmp_path: Path) -> None:
    domain_dir = tmp_path / "src" / "ark" / "domain"
    domain_dir.mkdir(parents=True)
    (domain_dir / "__init__.py").write_text("", encoding="utf-8")
    (domain_dir / "mod.py").write_text("from ..app import x\n", encoding="utf-8")

    violations = check_tree(tmp_path)
    assert any("ark.app" in v for v in violations), violations


def test_import_boundary_relative_from_dotdot_import_app(tmp_path: Path) -> None:
    domain_dir = tmp_path / "src" / "ark" / "domain"
    domain_dir.mkdir(parents=True)
    (domain_dir / "__init__.py").write_text("", encoding="utf-8")
    (domain_dir / "mod.py").write_text("from .. import app\n", encoding="utf-8")

    violations = check_tree(tmp_path)
    assert any("ark.app" in v for v in violations), violations


def test_import_boundary_nested_package_and_cross_adapter(tmp_path: Path) -> None:
    nested = tmp_path / "src" / "ark" / "domain" / "a" / "b"
    nested.mkdir(parents=True)
    (nested / "deep.py").write_text("from ....web import ui\n", encoding="utf-8")

    store = tmp_path / "src" / "ark" / "adapters" / "store"
    store.mkdir(parents=True)
    (store / "db.py").write_text("from ..git import repo\n", encoding="utf-8")

    violations = check_tree(tmp_path)
    assert any("ark.web" in v for v in violations), violations
    assert any("cross-adapter" in v and "ark.adapters.git" in v for v in violations), violations


def test_import_boundary_checks_ark_root_init(tmp_path: Path) -> None:
    ark_root = tmp_path / "src" / "ark"
    ark_root.mkdir(parents=True)
    (ark_root / "__init__.py").write_text("import ark.adapters\n", encoding="utf-8")

    violations = check_tree(tmp_path)
    assert any("__init__.py" in v and "ark.adapters" in v for v in violations), violations


def test_import_boundary_flags_importlib_import_module(tmp_path: Path) -> None:
    domain_dir = tmp_path / "src" / "ark" / "domain"
    domain_dir.mkdir(parents=True)
    (domain_dir / "dyn.py").write_text(
        'import importlib\nimportlib.import_module("ark.app")\n', encoding="utf-8"
    )

    violations = check_tree(tmp_path)
    assert any("ark.app" in v for v in violations), violations


def test_secret_scan_detects_openrouter_google_openai_proj_and_utf16(tmp_path: Path) -> None:
    for idx, key in enumerate((_fake_openrouter(), _fake_google(), _fake_openai_proj())):
        p_utf8 = tmp_path / f"probe_{idx}.txt"
        p_utf8.write_text(f"KEY={key}\n", encoding="utf-8")
        assert scan_files(tmp_path, [p_utf8]), f"Failed UTF-8 for {key[:10]}"

        p_utf16 = tmp_path / f"utf16_{idx}.txt"
        p_utf16.write_bytes(f"KEY={key}\n".encode("utf-16"))
        assert scan_files(tmp_path, [p_utf16]), f"Failed UTF-16 for {key[:10]}"


def test_secret_scan_never_skips_undecodable_files(tmp_path: Path) -> None:
    line = f"KEY={_fake_openrouter()}\n"
    cases = {
        "latin1.txt": b"caf\xe9 " + line.encode("ascii"),
        "utf16le.txt": line.encode("utf-16-le"),
        "utf16be.txt": line.encode("utf-16-be"),
        "blob.bin": b"\x00\x01\xff\xfe" + line.encode("ascii"),
    }
    for name, raw in cases.items():
        path = tmp_path / name
        path.write_bytes(raw)
        assert scan_files(tmp_path, [path]), f"secret missed in {name}"


def test_secret_scan_reports_line_and_ignores_clean_binary(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_bytes(f"one\ntwo\nKEY={_fake_openrouter()}\n".encode("utf-16"))
    assert scan_files(tmp_path, [path])[0].startswith("a.txt:3:")

    path.write_bytes(bytes(range(256)) * 8)
    assert scan_files(tmp_path, [path]) == []


def test_secret_scan_staged_reads_git_index_renames_and_special_names(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=tmp_path, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    # Commit old.txt first so spaced name.txt remains staged
    old_file = tmp_path / "old.txt"
    old_file.write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "add", "old.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    # 1. Staged content differs from disk content, plus filename with spaces
    secret_file = tmp_path / "spaced name.txt"
    secret_file.write_text(f"TOKEN={_fake_openrouter()}\n", encoding="utf-8")
    subprocess.run(["git", "add", "spaced name.txt"], cwd=tmp_path, check=True, capture_output=True)
    secret_file.write_text("TOKEN=clean\n", encoding="utf-8")

    # 2. Renamed file with a secret
    old_file.write_text(f"G={_fake_google()}\n", encoding="utf-8")
    subprocess.run(["git", "mv", "old.txt", "renamed file.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "renamed file.txt"], cwd=tmp_path, check=True)

    import sys

    script = Path(__file__).resolve().parent.parent / "tools" / "secret_scan.py"
    res = subprocess.run(
        [sys.executable, str(script), "--staged"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1, res.stdout + res.stderr
    assert "spaced name.txt" in res.stderr
    assert "renamed file.txt" in res.stderr


def test_secret_scan_reads_new_files_before_they_are_staged(tmp_path: Path) -> None:
    # B9c: the full check passed while a new, unstaged test file held a fake key;
    # only the pre-commit hook caught it. Ignored files stay out.
    import sys

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text(".ark/\n", encoding="utf-8")
    (tmp_path / "new.py").write_text(f"KEY = '{_fake_google()}'\n", encoding="utf-8")
    (tmp_path / ".ark").mkdir()
    (tmp_path / ".ark" / "run.log").write_text(f"{_fake_openrouter()}\n", encoding="utf-8")
    script = Path(__file__).resolve().parent.parent / "tools" / "secret_scan.py"
    res = subprocess.run([sys.executable, str(script)], cwd=tmp_path, capture_output=True)
    out = res.stdout.decode() + res.stderr.decode()
    assert res.returncode != 0 and "new.py:1" in out
    assert ".ark" not in out
