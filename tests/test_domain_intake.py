"""Tests for `ark.domain.intake` (S4.2, PRD FR-03 to FR-05)."""

from __future__ import annotations

import json

import pytest

from ark.domain.intake import (
    MAX_QUESTIONS,
    MAX_RESEARCH_TOTAL_BYTES,
    IntakeError,
    Question,
    ResearchDepth,
    SupportedScope,
    check_new_project,
    extract_json_object,
    judge_scope,
    parse_questions,
    questions_from_json,
    questions_to_json,
    render_answers,
    resolve_answers,
)

SCOPE = SupportedScope({"cli": "command-line tool", "library": "library"}, ("python",))


def _new(**changes: object) -> object:
    values: dict[str, object] = {"name": "Demo", "brief": "Count words.", "depth": "standard"}
    values.update(changes)
    return check_new_project(**values)  # type: ignore[arg-type]


# ------------------------------------------------------------ new project (FR-03, FR-43)


def test_a_plain_request_is_accepted_and_cleaned() -> None:
    got = check_new_project(name="  Demo ", brief="Count words.\r\nFast.\n", depth="quick")
    assert got.name == "Demo"
    assert got.brief == "Count words.\nFast."
    assert got.depth is ResearchDepth.QUICK
    assert got.research_files == ()


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"name": "  "}, "name"),
        ({"name": "x" * 101}, "name"),
        ({"brief": " \n "}, "empty"),
        ({"brief": "x" * 20_001}, "longer"),
        ({"depth": "huge"}, "depth"),
    ],
)
def test_bad_requests_are_refused(changes: dict[str, object], why: str) -> None:
    with pytest.raises(IntakeError, match=why):
        _new(**changes)


def test_research_files_are_read_as_text() -> None:
    got = check_new_project(
        name="D",
        brief="b",
        depth="skip",
        research_files=[("notes.md", "\ufeffSee https://a.example.org\r\n".encode())],
        check_research_files=False,
    )
    assert got.research_files[0].name == "notes.md"
    assert got.research_files[0].text == "See https://a.example.org\n"
    assert got.check_research_files is False


@pytest.mark.parametrize(
    ("name", "data", "why"),
    [
        ("../x.md", b"t", "not allowed"),
        ("a/b.md", b"t", "not allowed"),
        (".hidden.md", b"t", "not allowed"),
        ("notes.pdf", b"t", ".md or .txt"),
        ("notes.md", b"a\x00b", "not text"),
        ("notes.md", b"\xff\xfe\x00", "not text"),
        ("notes.txt", b"\xc3\x28", "UTF-8"),
        ("big.md", b"x" * 160_001, "larger"),
    ],
)
def test_bad_research_files_are_refused(name: str, data: bytes, why: str) -> None:
    with pytest.raises(IntakeError, match=why):
        _new(research_files=[(name, data)])


def test_research_files_have_count_total_and_name_limits() -> None:
    with pytest.raises(IntakeError, match="at most"):
        _new(research_files=[(f"n{i}.md", b"x") for i in range(11)])
    half = b"x" * (MAX_RESEARCH_TOTAL_BYTES // 2 + 1)
    with pytest.raises(IntakeError, match="together"):
        _new(research_files=[("a.md", half), ("b.md", half)])
    with pytest.raises(IntakeError, match="two research files"):
        _new(research_files=[("a.md", b"x"), ("A.md", b"y")])


# ------------------------------------------------------------ model replies


@pytest.mark.parametrize(
    ("reply", "ok"),
    [
        ('{"a": 1}', True),
        ('```json\n{"a": 1}\n```', True),
        ('```\n{"a": 1}\n```', True),
        ('Sure! {"a": 1}', False),
        ('{"a": 1} {"b": 2}', False),
        ("[1, 2]", False),
        ("{not json}", False),
        ("", False),
    ],
)
def test_only_a_single_json_object_is_read(reply: str, ok: bool) -> None:
    assert (extract_json_object(reply) is not None) is ok


# ------------------------------------------------------------ scope check (FR-04)


def test_a_supported_kind_and_language_pass() -> None:
    v = judge_scope('{"kind": "CLI", "language": "Python", "reason": "a tool"}', SCOPE)
    assert v is not None and v.supported
    assert (v.kind, v.language, v.language_assumed) == ("cli", "python", False)


def test_no_language_means_the_default_pack_as_an_assumption() -> None:
    v = judge_scope('{"kind": "library", "language": null, "reason": "r"}', SCOPE)
    assert v is not None and v.supported and v.language == "python" and v.language_assumed


@pytest.mark.parametrize(
    "reply",
    [
        '{"kind": "web_app", "language": "python", "reason": "a site", "supported": true}',
        '{"kind": "cli", "language": "rust", "reason": "r", "supported": true}',
        '{"kind": "mobile_app", "language": null, "reason": "an app"}',
    ],
)
def test_code_decides_support_whatever_the_model_says(reply: str) -> None:
    v = judge_scope(reply, SCOPE)
    assert v is not None and not v.supported
    msg = v.message(SCOPE)
    assert "command-line tool" in msg and "library" in msg and "python" in msg


@pytest.mark.parametrize(
    "reply",
    ["not json", '{"language": "python"}', '{"kind": "cli", "language": 3}', '{"kind": ""}'],
)
def test_unreadable_scope_replies_give_none(reply: str) -> None:
    assert judge_scope(reply, SCOPE) is None


# ------------------------------------------------------------ questions (FR-05)


def _q(
    text: str = "Which format?", *, skip: str | None = "text", contra: bool = False
) -> dict[str, object]:
    item: dict[str, object] = {"text": text, "why": "it changes output", "contradiction": contra}
    if skip is not None:
        item["if_skipped"] = skip
    return item


def _reply(questions: list[dict[str, object]], contradictions: list[str] | None = None) -> str:
    return json.dumps({"contradictions": contradictions or [], "questions": questions})


def test_good_questions_are_numbered_with_contradictions_first() -> None:
    got = parse_questions(
        _reply(
            [_q("A?"), _q("Fast or small?", skip="fast", contra=True)],
            ["it asks for both speed and tiny size"],
        )
    )
    assert got.ok
    assert [q.qid for q in got.questions] == ["q1", "q2"]
    assert got.questions[0].text == "Fast or small?" and got.questions[0].contradiction


def test_no_questions_is_fine() -> None:
    got = parse_questions(_reply([]))
    assert got.ok and got.questions == ()


def test_more_than_five_questions_is_a_problem() -> None:
    got = parse_questions(_reply([_q(f"Q{i}?") for i in range(MAX_QUESTIONS + 1)]))
    assert not got.ok
    assert len(got.questions) == MAX_QUESTIONS


def test_each_question_must_say_what_is_assumed_if_skipped() -> None:
    got = parse_questions(_reply([_q(skip=None)]))
    assert not got.ok and "assumes" in got.problems[0]


def test_a_contradiction_must_be_asked_about() -> None:
    got = parse_questions(_reply([_q()], ["two output formats"]))
    assert not got.ok and "contradictions" in got.problems[0]


@pytest.mark.parametrize(
    "reply",
    [
        "no json",
        '{"questions": "x"}',
        '{"questions": [], "contradictions": "x"}',
        '{"questions": [3]}',
        json.dumps({"questions": [{"text": "", "if_skipped": "x"}]}),
    ],
)
def test_malformed_question_replies_are_problems(reply: str) -> None:
    assert not parse_questions(reply).ok


def test_a_flag_that_is_not_true_is_not_a_contradiction() -> None:
    got = parse_questions(_reply([{"text": "A?", "if_skipped": "x", "contradiction": "yes"}]))
    assert got.ok and not got.questions[0].contradiction


QS = (
    Question("q1", "Fast or small?", "", "fast", contradiction=True),
    Question("q2", "Which format?", "", "text output"),
)


def test_skipped_questions_become_assumptions() -> None:
    resolved = resolve_answers(QS, {"q2": "  json  "})
    assert resolved[0].answer is None
    assert resolved[0].assumption == "ARK chose this reading: fast"
    assert resolved[1].answer == "json" and resolved[1].assumption is None
    text = render_answers(resolved)
    assert "Skipped. Assumption: ARK chose this reading: fast" in text
    assert "Answer: json" in text


def test_blank_answers_are_skips_and_unknown_ids_are_refused() -> None:
    assert resolve_answers(QS, {"q1": "  ", "q2": ""})[1].assumption == "text output"
    with pytest.raises(IntakeError, match="unknown"):
        resolve_answers(QS, {"q9": "x"})
    with pytest.raises(IntakeError, match="longer"):
        resolve_answers(QS, {"q1": "x" * 4_001})


def test_no_questions_renders_plainly() -> None:
    assert render_answers(()) == "No clarifying questions were asked."


def test_questions_round_trip_through_storage() -> None:
    assert questions_from_json(questions_to_json(QS)) == QS
    with pytest.raises(ValueError):
        questions_from_json("{}")
    with pytest.raises(ValueError):
        questions_from_json("[3]")
