"""Tests for `ark.domain.research` (S4.2, PRD FR-43 and FR-44)."""

from __future__ import annotations

from datetime import date

import pytest
from tests.research_fixtures import LINKS, submission

from ark.domain.intake import ResearchDepth
from ark.domain.research import (
    DEPTH_LIMIT_POINTS,
    DEPTH_MAX_TURNS,
    POINT,
    FindingKind,
    QuestionKey,
    Verdict,
    brief_from_json,
    brief_to_json,
    check_brief,
    depth_limit_micropoints,
    depth_session_cap,
    link_problem,
    links_in_text,
    needs_decision,
    normalize_link,
    render_brief,
)

DEPTHS = (ResearchDepth.QUICK, ResearchDepth.STANDARD, ResearchDepth.DEEP)


def test_depth_limits_match_the_prd() -> None:
    assert {d.value: DEPTH_LIMIT_POINTS[d] for d in DEPTHS} == {
        "quick": 20,
        "standard": 60,
        "deep": 150,
    }
    assert ResearchDepth.SKIP not in DEPTH_LIMIT_POINTS


@pytest.mark.parametrize("depth", DEPTHS)
def test_the_session_cap_leaves_a_turn_of_margin_under_the_limit(depth: ResearchDepth) -> None:
    limit = depth_limit_micropoints(depth)
    cap = depth_session_cap(depth)
    assert cap < limit
    assert limit - cap >= 3 * POINT
    assert limit - cap >= limit // 10
    assert DEPTH_MAX_TURNS[depth] <= 60


# ------------------------------------------------------------------ links


@pytest.mark.parametrize(
    "url",
    [
        "https://pypi.org/project/click/",
        "http://docs.python.org/3/",
        "https://sub.example.co.uk/a?b=c#d",
        "https://example.org:8443/x",
    ],
)
def test_public_links_are_allowed(url: str) -> None:
    assert link_problem(url) is None


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("javascript:alert(1)", "http"),
        ("ftp://example.org/x", "http"),
        ("file:///C:/Users/x", "http"),
        ("https://user:pw@example.org/", "user name"),
        ("https://127.0.0.1/", "IP address"),
        ("https://[::1]/", "IP address"),
        ("https://10.0.0.5/", "IP address"),
        ("http://localhost/", "public host"),
        ("http://intranet/", "public host"),
        ("https://printer.local/", "local"),
        ("https://svc.internal/", "local"),
        ("https://example.org/a b", "spaces"),
        ("https://example.org/\u202eevil", "control characters"),
        ("https://exämple.org/", "non-ASCII"),
        ("https://example.org:99999/", "parsed"),
        ("https://example.org/" + "a" * 2100, "too long"),
    ],
)
def test_unsafe_links_are_refused(url: str, why: str) -> None:
    problem = link_problem(url)
    assert problem is not None and why in problem


def test_links_compare_without_case_scheme_www_slash_or_fragment() -> None:
    a = normalize_link("HTTP://WWW.Example.org/Path/#top")
    assert a == normalize_link("https://example.org/Path")
    assert a != normalize_link("https://example.org/path")  # paths keep their case
    assert normalize_link("https://example.org/a?x=1") != normalize_link(
        "https://example.org/a?x=2"
    )


def test_links_are_found_in_text() -> None:
    text = "See https://a.example.org/x. And (https://b.example.org/y) and <http://c.example.org>."
    assert links_in_text(text) == (
        "https://a.example.org/x",
        "https://b.example.org/y",
        "http://c.example.org",
    )


# ------------------------------------------------------------------ the brief (FR-44)


def test_a_good_brief_passes() -> None:
    got = check_brief(submission(), LINKS)
    assert got.ok, got.problems
    assert got.brief is not None
    assert [a.question for a in got.brief.answers] == list(QuestionKey)
    assert got.brief.verdict is Verdict.FEASIBLE
    assert len(got.brief.facts()) == 4


def test_answers_are_put_in_question_order() -> None:
    sub = submission()
    sub["answers"] = list(reversed(sub["answers"]))
    got = check_brief(sub, LINKS)
    assert got.ok and got.brief is not None
    assert [a.question for a in got.brief.answers] == list(QuestionKey)


def test_every_question_must_be_answered_once() -> None:
    sub = submission()
    sub["answers"] = sub["answers"][:4]
    assert "feasibility" in " ".join(check_brief(sub, LINKS).problems)
    sub = submission()
    sub["answers"].append(sub["answers"][0])
    assert "twice" in " ".join(check_brief(sub, LINKS).problems)
    sub = submission()
    sub["answers"][0]["question"] = "history"
    assert not check_brief(sub, LINKS).ok
    sub = submission()
    sub["answers"][4]["findings"] = []
    assert "no findings" in " ".join(check_brief(sub, LINKS).problems)


def test_a_fact_needs_a_link_but_a_judgement_does_not() -> None:
    sub = submission()
    sub["answers"][1]["findings"][0]["sources"] = []
    problems = check_brief(sub, LINKS).problems
    assert any("a fact has no link" in p for p in problems)
    sub = submission()
    sub["answers"][1]["findings"][0]["kind"] = "judgement"
    sub["answers"][1]["findings"][0]["sources"] = []
    assert check_brief(sub, LINKS).ok


def test_a_link_the_session_never_saw_is_refused() -> None:
    sub = submission()
    sub["answers"][1]["findings"][0]["sources"] = ["https://made-up.example.org/page"]
    problems = check_brief(sub, LINKS).problems
    assert any("did not come from your searches" in p for p in problems)


def test_a_seen_link_counts_in_its_normal_form() -> None:
    seen = [*LINKS[1:], "http://www.pypi.org/project/click"]
    assert check_brief(submission(), seen).ok


def test_unsafe_seen_links_do_not_count() -> None:
    sub = submission()
    sub["answers"][1]["findings"][0]["sources"] = ["http://127.0.0.1:8080/"]
    problems = check_brief(sub, [*LINKS, "http://127.0.0.1:8080/"]).problems
    assert any("IP address" in p for p in problems)


def test_a_conflict_needs_a_link_for_each_side() -> None:
    sub = submission(conflicts=[{"text": "They disagree.", "sources": [LINKS[0]]}])
    assert any("each side" in p for p in check_brief(sub, LINKS).problems)


def test_already_solved_names_the_tool_with_a_seen_link() -> None:
    sub = submission(verdict="already_solved")
    assert any("existing_tool" in p for p in check_brief(sub, LINKS).problems)
    sub = submission(verdict="already_solved", existing_tool={"name": "wc", "source": LINKS[3]})
    got = check_brief(sub, LINKS)
    assert got.ok and got.brief is not None and needs_decision(got.brief)
    sub = submission(
        verdict="already_solved", existing_tool={"name": "wc", "source": "https://x.example.org/"}
    )
    assert not check_brief(sub, LINKS).ok
    sub = submission(verdict="already_solved", existing_tool={"name": "wc"})
    assert not check_brief(sub, LINKS).ok


@pytest.mark.parametrize(
    "changes",
    [
        {"verdict": "great"},
        {"verdict_reason": ""},
        {"summary": "x" * 1_300},
        {"conflicts": [{"sources": LINKS[:2]}]},
        {"unknowns": [{"would_settle": "x"}]},
    ],
)
def test_shape_problems_are_reported(changes: dict[str, object]) -> None:
    assert not check_brief(submission(**changes), LINKS).ok


def test_bad_finding_entries_are_reported() -> None:
    sub = submission()
    sub["answers"][0]["findings"] += [3, {"kind": "rumour", "text": "x"}, {"kind": "fact"}]
    sub["answers"][1]["findings"][0]["sources"] = "https://pypi.org/project/click/"
    problems = " ".join(check_brief(sub, LINKS).problems)
    assert "not an object" in problems
    assert "fact or judgement" in problems
    assert "`text` is missing" in problems
    assert "list of links" in problems


def test_too_many_links_or_findings_are_reported() -> None:
    sub = submission()
    sub["answers"][1]["findings"][0]["sources"] = list(LINKS) * 2
    assert any("at most 5 links" in p for p in check_brief(sub, LINKS).problems)
    sub = submission()
    sub["answers"][4]["findings"] = [{"kind": "judgement", "text": f"j{i}"} for i in range(80)]
    assert any("at most 80" in p for p in check_brief(sub, LINKS).problems)


@pytest.mark.parametrize("verdict", ["doubtful", "already_solved"])
def test_only_a_feasible_brief_moves_on_without_asking(verdict: str) -> None:
    good = check_brief(submission(), LINKS).brief
    assert good is not None and not needs_decision(good)
    extra = (
        {"existing_tool": {"name": "wc", "source": LINKS[3]}} if verdict == "already_solved" else {}
    )
    other = check_brief(submission(verdict=verdict, **extra), LINKS).brief
    assert other is not None and needs_decision(other)


# ------------------------------------------------------------------ rendering


def test_the_rendered_brief_separates_facts_from_judgement_and_dates_links() -> None:
    brief = check_brief(submission(), LINKS).brief
    assert brief is not None
    text = render_brief(brief, read_on=date(2026, 12, 23), depth=ResearchDepth.STANDARD)
    assert "**Verdict: Feasible.**" in text
    assert "Read on: 2026-12-23" in text
    exists = text.split("## What already exists?")[1].split("## ")[0]
    assert exists.index("Facts:") < exists.index("Judgement:")
    assert "wc counts words but not frequencies. [1]" in exists
    for n, url in enumerate(brief.links(), start=1):
        assert f"{n}. {url} (read 2026-12-23)" in text
    assert "## Conflicting sources" in text and "## Unanswered questions" in text
    assert "(would settle it: ask the user)" in text


def test_an_empty_conflicts_list_says_so() -> None:
    brief = check_brief(submission(conflicts=[], unknowns=[]), LINKS).brief
    assert brief is not None
    text = render_brief(brief, read_on=date(2026, 1, 1), depth=ResearchDepth.QUICK)
    assert "- None found." in text and "- None." in text


def test_the_brief_round_trips_through_storage() -> None:
    brief = check_brief(
        submission(verdict="already_solved", existing_tool={"name": "wc", "source": LINKS[3]}),
        LINKS,
    ).brief
    assert brief is not None
    assert brief_from_json(brief_to_json(brief)) == brief
    assert brief.answers[0].findings[0].kind is FindingKind.FACT
    with pytest.raises(ValueError):
        brief_from_json("[]")
    with pytest.raises(ValueError):
        brief_from_json('{"summary": "x"}')
