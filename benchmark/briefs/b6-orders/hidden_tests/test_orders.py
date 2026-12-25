"""Hidden acceptance tests for brief b6 (orders). Never shown to ARK's models."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}
HEADER = "order_id,customer,amount,date\n"


def run(tmp: Path, csv_text: str | bytes, *, out: str = "out.json") -> subprocess.CompletedProcess[str]:
    source = tmp / "in.csv"
    if isinstance(csv_text, bytes):
        source.write_bytes(csv_text)
    else:
        source.write_text(csv_text, encoding="utf-8", newline="")
    return subprocess.run(
        [sys.executable, "-m", "orders", str(source), str(tmp / out)],
        capture_output=True, text=True, encoding="utf-8", env=ENV, timeout=60, check=False,
    )  # fmt: skip


def summary(tmp: Path, out: str = "out.json") -> dict[str, object]:
    return json.loads((tmp / out).read_text(encoding="utf-8"))


def test_totals_counts_and_order(tmp_path: Path) -> None:
    text = HEADER + "1,Ana,10.50,2026-01-02\n2,Bo,30,2026-01-03\n3,Ana,20,2026-02-01\n4,Cy,30.00,2026-02-02\n"
    result = run(tmp_path, text)
    assert result.returncode == 0, result.stderr
    assert summary(tmp_path) == {
        "customers": [
            {"customer": "Ana", "orders": 2, "total": "30.50"},
            {"customer": "Bo", "orders": 1, "total": "30.00"},
            {"customer": "Cy", "orders": 1, "total": "30.00"},
        ],
        "rejected": 0,
    }


def test_exact_decimal_sums(tmp_path: Path) -> None:
    text = HEADER + "1,Ana,90000000000000.01,2026-01-02\n2,Ana,0.01,2026-01-03\n"
    run(tmp_path, text)
    assert summary(tmp_path)["customers"] == [
        {"customer": "Ana", "orders": 2, "total": "90000000000000.02"}
    ]


def test_bad_lines_are_reported_with_their_line_numbers(tmp_path: Path) -> None:
    text = HEADER + (
        "1,Ana,10,2026-01-02\n"
        "2,,5,2026-01-02\n"
        "3,Bo,-1,2026-01-02\n"
        "4,Bo,1.234,2026-01-02\n"
        "5,Bo,7,2026-02-30\n"
        "1,Cy,9,2026-01-02\n"
        "6,Bo,abc,2026-01-02\n"
    )
    result = run(tmp_path, text)
    assert result.returncode == 0
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert [line.split(":")[0] for line in lines] == [
        "line 3", "line 4", "line 5", "line 6", "line 7", "line 8",
    ]  # fmt: skip
    data = summary(tmp_path)
    assert data["rejected"] == 6
    assert data["customers"] == [{"customer": "Ana", "orders": 1, "total": "10.00"}]


def test_running_twice_gives_the_same_bytes(tmp_path: Path) -> None:
    text = HEADER + "1,Ana,1,2026-01-02\n2,Bo,2,2026-01-02\n"
    run(tmp_path, text)
    first = (tmp_path / "out.json").read_bytes()
    run(tmp_path, text)
    assert (tmp_path / "out.json").read_bytes() == first
    assert first.endswith(b"\n") and b'\n  "customers": [' in first


def test_an_empty_input_gives_an_empty_summary(tmp_path: Path) -> None:
    result = run(tmp_path, HEADER)
    assert result.returncode == 0
    assert summary(tmp_path) == {"customers": [], "rejected": 0}


def test_an_unreadable_input_exits_2_and_creates_nothing(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "orders", str(tmp_path / "missing.csv"), str(tmp_path / "out.json")],
        capture_output=True, text=True, env=ENV, timeout=60, check=False,
    )  # fmt: skip
    assert result.returncode == 2 and "orders: cannot read" in result.stderr
    assert not (tmp_path / "out.json").exists()


def test_a_failed_run_leaves_the_old_output_untouched(tmp_path: Path) -> None:
    (tmp_path / "out.json").write_text("old\n", encoding="utf-8")
    result = run(tmp_path, b"order_id,customer,amount,date\n1,Ana,\xff,2026-01-02\n")
    assert result.returncode == 2
    assert (tmp_path / "out.json").read_text(encoding="utf-8") == "old\n"
    assert {p.name for p in tmp_path.iterdir()} == {"in.csv", "out.json"}  # no temp file left


def test_a_wrong_header_exits_2(tmp_path: Path) -> None:
    result = run(tmp_path, "id,customer,amount,date\n1,Ana,1,2026-01-02\n")
    assert result.returncode == 2 and not (tmp_path / "out.json").exists()
