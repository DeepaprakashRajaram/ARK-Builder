"""B12: the beta suite's list, order, grading report and comparison table."""

from __future__ import annotations

from pathlib import Path

import pytest
from tools.run_beta_suite import (
    SUITE,
    Brief,
    load_suite,
    next_brief,
    parse_grade,
    project_name,
    report,
)

REPO = Path(__file__).resolve().parents[1]


def test_the_suite_has_one_brief_per_kind_and_every_file_exists() -> None:
    suite = load_suite(SUITE)
    kinds = {b.kind for b in suite}
    assert kinds >= {
        "cli",
        "library",
        "http_api",
        "web_app",
        "mobile_app",
        "desktop_app",
        "data_pipeline",
        "security_tool",
        "infrastructure",
        "ml_model",
    }
    assert {b.language for b in suite} == {"python", "typescript", "go", "rust", "terraform"}
    for b in suite:
        assert (REPO / b.brief).is_file(), b.brief
        if b.hidden:
            assert (REPO / "benchmark" / "briefs" / b.hidden / "hidden_tests").is_dir(), b.id


def test_a_bad_grader_or_a_repeated_id_is_refused(tmp_path: Path) -> None:
    entry = (
        '[[briefs]]\nid = "x"\nkind = "cli"\nlanguage = "python"\nbrief = "b.md"\ngrader = "{g}"\n'
    )
    bad = tmp_path / "bad.toml"
    bad.write_text(entry.format(g="vibes"), encoding="utf-8")
    with pytest.raises(ValueError, match="grader"):
        load_suite(bad)
    twice = tmp_path / "twice.toml"
    twice.write_text(entry.format(g="acceptance") * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="unique"):
        load_suite(twice)


SUITE_3 = [
    Brief("b1-a", "cli", "python", "a.md", "hidden:b1-a"),
    Brief("b2-b", "library", "python", "b.md", "acceptance"),
    Brief("w1-c", "web_app", "typescript", "c.md", "acceptance"),
]


def test_a_paused_run_is_resumed_before_a_new_brief_starts() -> None:
    assert next_brief(SUITE_3, {}) == SUITE_3[0]
    done = {"b1-a": {"ark": {"state": "completed"}}}
    assert next_brief(SUITE_3, done) == SUITE_3[1]
    paused = {**done, "b2-b": {"ark": {"state": "paused", "results": "x"}}}
    assert next_brief(SUITE_3, paused) == SUITE_3[1]
    finished = {k: {"ark": {"state": "incomplete"}} for k in ("b1-a", "b2-b", "w1-c")}
    assert next_brief(SUITE_3, finished) is None
    assert project_name(SUITE_3[0]) == "a" and SUITE_3[0].hidden == "b1-a"
    assert SUITE_3[1].hidden == ""


def test_the_graders_report_is_read_from_its_output() -> None:
    report_json = (
        '{\n  "brief": "b6",\n  "ok": true,\n  "total": 8,\n  "passed": 8,\n  "failed": []\n}\n'
    )
    output = "sandbox python 3.14\ncopying in: pytest\n" + report_json
    assert parse_grade(output) == {"ok": True, "total": 8, "passed": 8, "failed": []}


def test_the_comparison_table_shows_both_tools() -> None:
    results = {
        "b1-a": {
            "ark": {
                "state": "completed",
                "points": 90,
                "hidden": {"ok": True, "passed": 8, "total": 8},
            },
            "plain": {"points": 60, "hidden": {"ok": False, "passed": 6, "total": 8}},
        }
    }
    table = report(SUITE_3, results).splitlines()
    assert table[2] == "| b1-a | cli | python | completed | 90 | 8/8 ok | 6/8 | 60 |"
    assert table[3].startswith("| b2-b | library | python | - | - | - | - | - |")
