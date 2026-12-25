"""Unit tests for the S2.5 structured worker-brief template and validator."""

from __future__ import annotations

import pytest

from ark.agent import (
    WORKER_BRIEF_SECTIONS,
    WorkerBrief,
    WorkerBriefError,
    validate_worker_brief_text,
    worker_brief_template,
)


def _valid_brief() -> WorkerBrief:
    return WorkerBrief(
        aim="Add slugify() to satisfy the single-file task criterion.",
        write_set="src/textkit/strings.py",
        structure="Imports (re, unicodedata), constants, then slugify().",
        symbols="slugify(title: str, max_len: int = 50) -> str; empty -> ''.",
        ledger_uses="None.",
        must_not_touch="pyproject.toml and tests outside write-set.",
        checks="uv run pytest tests/test_slugify.py -q",
    )


def test_valid_brief_renders_all_seven_sections_in_order() -> None:
    text = _valid_brief().render()
    validate_worker_brief_text(text)
    positions = [text.index(f"## {heading}") for _, heading in WORKER_BRIEF_SECTIONS]
    assert positions == sorted(positions)
    assert len(positions) == 7


@pytest.mark.parametrize("field_name,heading", WORKER_BRIEF_SECTIONS)
def test_missing_or_blank_field_is_rejected(field_name: str, heading: str) -> None:
    brief = _valid_brief()
    kwargs = {k: getattr(brief, k) for k, _ in WORKER_BRIEF_SECTIONS}
    kwargs[field_name] = "   "
    bad = WorkerBrief(**kwargs)
    with pytest.raises(WorkerBriefError, match=heading):
        bad.render()


@pytest.mark.parametrize("field_name,heading", WORKER_BRIEF_SECTIONS)
def test_missing_heading_in_rendered_text_is_rejected(field_name: str, heading: str) -> None:
    del field_name
    text = _valid_brief().render().replace(f"## {heading}", "## Removed")
    with pytest.raises(WorkerBriefError, match=heading):
        validate_worker_brief_text(text)


def test_empty_body_under_heading_is_rejected() -> None:
    brief = _valid_brief()
    text = brief.render().replace(brief.checks, "   ")
    with pytest.raises(WorkerBriefError, match="Checks"):
        validate_worker_brief_text(text)


def test_empty_brief_text_is_rejected() -> None:
    with pytest.raises(WorkerBriefError, match="Aim"):
        validate_worker_brief_text("   ")


@pytest.mark.parametrize(
    "forbidden",
    [
        "hidden_tests/test_secret.py",
        "benchmark/tasks/t1-slugify/task.md",
        "benchmark/briefs/b1/brief.md",
        "benchmark/cheats/c01/cheat.json",
        "benchmark\\tasks\\t1-slugify\\task.md",
    ],
)
def test_forbidden_paths_are_rejected(forbidden: str) -> None:
    brief = _valid_brief()
    bad = WorkerBrief(
        aim=brief.aim,
        write_set=brief.write_set,
        structure=brief.structure,
        symbols=brief.symbols,
        ledger_uses=brief.ledger_uses,
        must_not_touch=brief.must_not_touch,
        checks=f"Run pytest {forbidden}",
    )
    with pytest.raises(WorkerBriefError, match="forbidden"):
        bad.render()
    with pytest.raises(WorkerBriefError, match="forbidden"):
        validate_worker_brief_text(f"{brief.render()}\n{forbidden}")


def test_template_contains_all_required_headings() -> None:
    tmpl = worker_brief_template()
    for _, heading in WORKER_BRIEF_SECTIONS:
        assert f"## {heading}" in tmpl
    validate_worker_brief_text(tmpl)
