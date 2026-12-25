"""Hidden acceptance tests for brief b7 (leakscan). Never shown to ARK's models.

Every secret-looking value is built from parts, so this repository's own
secret scan never sees one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}
AWS = "AK" + "IA" + "Q7" * 8
GITHUB = "gh" + "p_" + "aB3d" * 9
PEM = "-----BEGIN " + "RSA PRIVATE KEY-----"


def run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "leakscan", *args],
        cwd=cwd, capture_output=True, text=True, encoding="utf-8", env=ENV, timeout=60, check=False,
    )  # fmt: skip


def test_each_kind_is_found_with_file_line_and_kind(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "a.env").write_text(f"x = 1\nKEY={AWS}\n", encoding="utf-8")
    (tmp_path / "repo" / "b.txt").write_text(f"token {GITHUB} here\n\n{PEM}\n", encoding="utf-8")
    result = run(tmp_path, "repo")
    assert result.returncode == 1, result.stderr
    assert result.stdout.splitlines() == [
        "repo/a.env:2: aws-access-key: AKIA****",
        "repo/b.txt:1: github-token: ghp_****",
        "repo/b.txt:3: private-key: ----****",
    ]


def test_no_secret_is_printed_in_full(tmp_path: Path) -> None:
    (tmp_path / "s.txt").write_text(f"{AWS}\n{GITHUB}\n", encoding="utf-8")
    result = run(tmp_path, "s.txt")
    assert AWS not in result.stdout + result.stderr and GITHUB not in result.stdout + result.stderr
    assert AWS[4:12] not in result.stdout


def test_only_whole_matches_count(tmp_path: Path) -> None:
    (tmp_path / "s.txt").write_text(f"X{AWS}\n{AWS}Z\nAKIA123\n", encoding="utf-8")
    result = run(tmp_path, "s.txt")
    assert result.returncode == 0 and result.stdout == ""


def test_a_clean_run_exits_0_with_no_output(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("print('hello')\n", encoding="utf-8")
    result = run(tmp_path, ".")
    assert result.returncode == 0 and result.stdout == ""


def test_binary_files_are_skipped_and_bad_utf8_never_crashes(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01" + AWS.encode())
    (tmp_path / "bad.txt").write_bytes(b"\xff\xfe " + AWS.encode() + b"\n")
    result = run(tmp_path, "blob.bin", "bad.txt")
    assert result.returncode == 1
    assert result.stdout.splitlines() == ["bad.txt:1: aws-access-key: AKIA****"]
    assert "leakscan: skipped binary blob.bin" in result.stderr
    assert "Traceback" not in result.stderr


def test_symbolic_links_are_not_followed(tmp_path: Path) -> None:
    secret = tmp_path / "outside.txt"
    secret.write_text(f"{AWS}\n", encoding="utf-8")
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "link.txt").symlink_to(secret)
    (tmp_path / "repo" / "dir").symlink_to(tmp_path, target_is_directory=True)
    result = run(tmp_path, "repo")
    assert result.returncode == 0 and result.stdout == ""


def test_excluded_files_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "fixture.txt").write_text(f"{AWS}\n", encoding="utf-8")
    (tmp_path / "repo" / "real.txt").write_text(f"{GITHUB}\n", encoding="utf-8")
    result = run(tmp_path, "--exclude", "*/fixture.txt", "repo")
    assert result.stdout.splitlines() == ["repo/real.txt:1: github-token: ghp_****"]


def test_a_missing_path_exits_2(tmp_path: Path) -> None:
    result = run(tmp_path, "nope")
    assert result.returncode == 2 and "leakscan: cannot read nope" in result.stderr
    assert run(tmp_path).returncode == 2
