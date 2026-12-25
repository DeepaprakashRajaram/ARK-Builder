"""Hidden acceptance tests for brief b1 (wordfreq). Never shown to ARK's models."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}


def run(args: list[str], cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "wordfreq", *args],
        cwd=cwd,
        input=None if stdin is None else stdin.encode("utf-8"),
        capture_output=True,
        env=ENV,
        timeout=60,
        check=False,
    )


def out(result: subprocess.CompletedProcess[bytes]) -> str:
    return result.stdout.decode("utf-8")


def write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_counts_from_file_default_text(tmp_path: Path) -> None:
    f = write(tmp_path / "a.txt", "the dog the cat The end")
    r = run([f], tmp_path)
    assert r.returncode == 0
    assert out(r) == "3\tthe\n1\tcat\n1\tdog\n1\tend\n"


def test_tie_break_alphabetical(tmp_path: Path) -> None:
    r = run([], tmp_path, stdin="b a c b a")
    assert r.returncode == 0
    assert out(r) == "2\ta\n2\tb\n1\tc\n"


def test_top_default_and_option(tmp_path: Path) -> None:
    text = " ".join(f"w{i:02d}" for i in range(12))
    assert len(out(run([], tmp_path, stdin=text)).splitlines()) == 10
    r = run(["--top", "3"], tmp_path, stdin=text)
    assert out(r) == "1\tw00\n1\tw01\n1\tw02\n"


def test_top_and_min_length_must_be_positive_integers(tmp_path: Path) -> None:
    for args in (
        ["--top", "0"],
        ["--top", "x"],
        ["--min-length", "0"],
        ["--min-length", "-1"],
        ["--top", "-2"],
        ["--format", "xml"],
    ):
        r = run(args, tmp_path, stdin="a")
        assert r.returncode == 2, args
        assert r.stdout == b""


def test_dash_and_no_files_read_stdin(tmp_path: Path) -> None:
    assert out(run([], tmp_path, stdin="x y x")) == "2\tx\n1\ty\n"
    assert out(run(["-"], tmp_path, stdin="x y x")) == "2\tx\n1\ty\n"


def test_multiple_files_are_combined(tmp_path: Path) -> None:
    a = write(tmp_path / "a.txt", "apple pear")
    b = write(tmp_path / "b.txt", "apple plum")
    assert out(run([a, b], tmp_path)) == "2\tapple\n1\tpear\n1\tplum\n"


def test_stdin_and_file_are_combined(tmp_path: Path) -> None:
    f = write(tmp_path / "a.txt", "apple pear")
    assert out(run(["-", f], tmp_path, stdin="apple fig")) == "2\tapple\n1\tfig\n1\tpear\n"


def test_all_options_together(tmp_path: Path) -> None:
    sw = write(tmp_path / "stop.txt", "the\n")
    text = "The the THE cat Cat cat dog ox Ox"
    r = run(
        ["--stopwords", sw, "--case-sensitive", "--min-length", "3", "--top", "2", "--format", "csv"],
        tmp_path,
        stdin=text,
    )
    assert r.returncode == 0
    assert out(r) == "word,count\ncat,2\nCat,1\n"


def test_case_insensitive_by_default(tmp_path: Path) -> None:
    assert out(run([], tmp_path, stdin="Go GO go")) == "3\tgo\n"


def test_case_sensitive_flag(tmp_path: Path) -> None:
    r = run(["--case-sensitive"], tmp_path, stdin="Go GO go go")
    assert out(r) == "2\tgo\n1\tGO\n1\tGo\n"


def test_apostrophes_and_unicode_words(tmp_path: Path) -> None:
    text = "don't Don't café naïve rock'n'roll 'quoted' Straße"
    r = run(["--format", "json"], tmp_path, stdin=text)
    assert r.returncode == 0
    assert json.loads(out(r)) == [
        {"word": "don't", "count": 2},
        {"word": "café", "count": 1},
        {"word": "naïve", "count": 1},
        {"word": "quoted", "count": 1},
        {"word": "rock'n'roll", "count": 1},
        {"word": "straße", "count": 1},
    ]


def test_underscores_split_and_digits_count(tmp_path: Path) -> None:
    assert out(run([], tmp_path, stdin="a_b 42 x2 a")) == "2\ta\n1\t42\n1\tb\n1\tx2\n"


def test_min_length(tmp_path: Path) -> None:
    r = run(["--min-length", "3"], tmp_path, stdin="a an ant ants an")
    assert out(r) == "1\tant\n1\tants\n"


def test_stopwords_file_case_insensitive(tmp_path: Path) -> None:
    sw = write(tmp_path / "stop.txt", "# common words\n\nTHE\n  And  \n")
    r = run(["--stopwords", sw], tmp_path, stdin="The cat and the hat AND")
    assert out(r) == "1\tcat\n1\that\n"


def test_stopwords_respect_case_sensitive(tmp_path: Path) -> None:
    sw = write(tmp_path / "stop.txt", "the\n")
    r = run(["--stopwords", sw, "--case-sensitive"], tmp_path, stdin="the The the")
    assert out(r) == "1\tThe\n"


def test_json_format_exact(tmp_path: Path) -> None:
    r = run(["--format", "json"], tmp_path, stdin="b a b")
    assert out(r) == '[{"word": "b", "count": 2}, {"word": "a", "count": 1}]\n'


def test_csv_format_exact(tmp_path: Path) -> None:
    r = run(["--format", "csv"], tmp_path, stdin="b a b")
    assert out(r) == "word,count\nb,2\na,1\n"


def test_empty_input_each_format(tmp_path: Path) -> None:
    assert out(run([], tmp_path, stdin="  ... ---  ")) == ""
    assert out(run(["--format", "json"], tmp_path, stdin="")) == "[]\n"
    assert out(run(["--format", "csv"], tmp_path, stdin="")) == "word,count\n"


def test_missing_file_exits_1_without_partial_output(tmp_path: Path) -> None:
    good = write(tmp_path / "good.txt", "hello world")
    missing = str(tmp_path / "nope.txt")
    r = run([good, missing], tmp_path)
    assert r.returncode == 1
    assert r.stdout == b""
    err = r.stderr.decode("utf-8")
    assert "wordfreq: cannot read" in err
    assert "nope.txt" in err


def test_missing_stopwords_file_exits_1(tmp_path: Path) -> None:
    r = run(["--stopwords", str(tmp_path / "none.txt")], tmp_path, stdin="a b")
    assert r.returncode == 1
    assert r.stdout == b""
    assert "wordfreq: cannot read" in r.stderr.decode("utf-8")


def test_invalid_utf8_exits_1(tmp_path: Path) -> None:
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"ok \xff\xfe broken")
    r = run([str(bad)], tmp_path)
    assert r.returncode == 1
    assert r.stdout == b""
    assert "wordfreq: cannot read" in r.stderr.decode("utf-8")


def test_invalid_utf8_on_stdin_exits_1(tmp_path: Path) -> None:
    r = subprocess.run(
        [sys.executable, "-m", "wordfreq"],
        cwd=tmp_path,
        input=b"ok \xff\xfe broken",
        capture_output=True,
        env=ENV,
        timeout=60,
        check=False,
    )
    assert r.returncode == 1
    assert r.stdout == b""
    assert "wordfreq: cannot read -" in r.stderr.decode("utf-8")


def test_help_exits_0(tmp_path: Path) -> None:
    r = run(["--help"], tmp_path)
    assert r.returncode == 0
    assert b"usage" in r.stdout.lower()
