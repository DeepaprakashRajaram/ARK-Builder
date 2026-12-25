"""Intake: the new-project request, the scope check and clarifying questions (S4.2).

PRD FR-03 to FR-05 and FR-43; ARCHITECTURE §5. Pure functions only.

Model output is untrusted. ARK reads the scope check's *facts* (kind and
language) and decides in code whether they are supported; a model's own
"supported" opinion is never read. Questions are checked against FR-05 before
the user sees them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

#: FR-03: limits on what the new-project page accepts.
MAX_BRIEF_CHARS = 20_000
MAX_RESEARCH_FILES = 10
MAX_RESEARCH_FILE_BYTES = 160_000
#: All attached files together; they go into one prompt (80K-token cap, ADR-015).
MAX_RESEARCH_TOTAL_BYTES = 160_000
RESEARCH_FILE_SUFFIXES = (".md", ".txt")
#: FR-05: at most five questions, in one batch.
MAX_QUESTIONS = 5
MAX_QUESTION_CHARS = 600
MAX_ANSWER_CHARS = 4_000

_FILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}$")


class ResearchDepth(StrEnum):
    """FR-43: the user picks the depth; *standard* is the default."""

    SKIP = "skip"
    QUICK = "quick"
    STANDARD = "standard"
    DEEP = "deep"


DEFAULT_DEPTH = ResearchDepth.STANDARD


class IntakeError(ValueError):
    """A new-project request ARK refuses, with the reason the user sees."""


@dataclass(frozen=True)
class ResearchFile:
    """A research file the user attached (FR-43). Its text is untrusted data."""

    name: str
    text: str


@dataclass(frozen=True)
class NewProject:
    """A checked new-project request (FR-03)."""

    name: str
    brief: str
    depth: ResearchDepth
    research_files: tuple[ResearchFile, ...] = ()
    check_research_files: bool = True


def check_new_project(
    *,
    name: str,
    brief: str,
    depth: str,
    research_files: Sequence[tuple[str, bytes]] = (),
    check_research_files: bool = True,
) -> NewProject:
    """Check a new-project request, or raise `IntakeError` naming what is wrong.

    The directory rule (missing or empty) is checked by `app`, which owns the
    file system; this checks everything else.
    """
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 100:
        raise IntakeError("the project name must be 1 to 100 characters")
    text = brief.replace("\r\n", "\n").strip()
    if not text:
        raise IntakeError("the brief is empty")
    if len(text) > MAX_BRIEF_CHARS:
        raise IntakeError(f"the brief is longer than {MAX_BRIEF_CHARS} characters")
    try:
        chosen = ResearchDepth(depth)
    except ValueError:
        raise IntakeError(f"unknown research depth: {depth!r}") from None
    if len(research_files) > MAX_RESEARCH_FILES:
        raise IntakeError(f"at most {MAX_RESEARCH_FILES} research files can be attached")
    if sum(len(data) for _, data in research_files) > MAX_RESEARCH_TOTAL_BYTES:
        raise IntakeError(
            f"the research files together are larger than {MAX_RESEARCH_TOTAL_BYTES} bytes"
        )
    files: list[ResearchFile] = []
    seen: set[str] = set()
    for raw_name, data in research_files:
        files.append(_research_file(raw_name, data))
        key = files[-1].name.lower()
        if key in seen:
            raise IntakeError(f"two research files are named {files[-1].name!r}")
        seen.add(key)
    return NewProject(clean_name, text, chosen, tuple(files), check_research_files)


def _research_file(raw_name: str, data: bytes) -> ResearchFile:
    name = raw_name.strip()
    if not _FILE_NAME_RE.fullmatch(name) or ".." in name:
        raise IntakeError(f"research file name not allowed: {raw_name!r}")
    if not name.lower().endswith(RESEARCH_FILE_SUFFIXES):
        raise IntakeError(f"research files must be .md or .txt: {name!r}")
    if len(data) > MAX_RESEARCH_FILE_BYTES:
        raise IntakeError(f"research file {name!r} is larger than {MAX_RESEARCH_FILE_BYTES} bytes")
    if b"\x00" in data:
        raise IntakeError(f"research file {name!r} is not text")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IntakeError(f"research file {name!r} is not UTF-8 text") from None
    return ResearchFile(name, text.replace("\r\n", "\n"))


# ------------------------------------------------------------ model output


def extract_json_object(text: str) -> Mapping[str, object] | None:
    """The single JSON object in a model's reply, or None.

    A fenced block is allowed. Anything else around the object, or a second
    object, means the reply is not trusted.
    """
    body = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", body, flags=re.DOTALL)
    if fence is not None:
        body = fence.group(1).strip()
    if not body.startswith("{") or not body.endswith("}"):
        return None
    try:
        value: object = json.loads(body)
    except ValueError:
        return None
    return as_object(value)


def as_object(value: object) -> dict[str, object] | None:
    """A parsed JSON object as a plain dict with string keys; anything else as None."""
    if not isinstance(value, dict):
        return None
    items = cast(dict[object, object], value).items()
    return {str(k): v for k, v in items}


def as_list(value: object) -> list[object] | None:
    """A parsed JSON array as a plain list; anything else as None."""
    return list(cast(list[object], value)) if isinstance(value, list) else None


def text_problem(value: object, limit: int) -> str:
    """Why `value` is not acceptable text: "" if it is, else what to fix.

    A submit check tells the model exactly which: missing, not text, or too
    long with its length and the limit. "Missing" for an overlong field sends
    the model round in circles resending the same text.
    """
    if value is None:
        return "is missing"
    if not isinstance(value, str):
        return "must be text"
    clean = value.strip()
    if not clean:
        return "is empty"
    if len(clean) > limit:
        return f"is {len(clean)} characters; shorten it to at most {limit}"
    return ""


def _text(obj: Mapping[str, object], key: str, limit: int) -> str | None:
    value = obj.get(key)
    if not isinstance(value, str):
        return None
    clean = value.strip()
    if not clean or len(clean) > limit:
        return None
    return clean


# ------------------------------------------------------------ scope check (FR-04)


@dataclass(frozen=True)
class SupportedScope:
    """What this ARK can build: project kinds and languages from its stack packs."""

    kinds: Mapping[str, str]  # kind id -> name shown to the user
    languages: tuple[str, ...]  # pack ids, the first is the default

    def describe(self) -> str:
        kinds = ", ".join(self.kinds.values())
        langs = ", ".join(self.languages)
        return f"{kinds} (language: {langs})"


@dataclass(frozen=True)
class ScopeVerdict:
    supported: bool
    kind: str
    language: str
    reason: str
    language_assumed: bool = False

    def message(self, scope: SupportedScope) -> str:
        if self.supported:
            return f"Supported: {scope.kinds.get(self.kind, self.kind)} in {self.language}."
        return (
            f"ARK cannot build this ({self.kind}, {self.language}): {self.reason} "
            f"ARK builds: {scope.describe()}."
        )


#: B9d: other names a brief or the classifier gives a pack's language.
LANGUAGE_ALIASES = {
    "opentofu": "terraform",
    "tofu": "terraform",
    "hcl": "terraform",
    "golang": "go",
}


def judge_scope(reply: str, scope: SupportedScope) -> ScopeVerdict | None:
    """Decide in code whether the classified brief is supported; None if unreadable.

    The reply must name a `kind` and may name a `language`. No language means
    the default pack's, recorded as an assumption.
    """
    obj = extract_json_object(reply)
    if obj is None:
        return None
    kind = _text(obj, "kind", 40)
    reason = _text(obj, "reason", 600) or ""
    if kind is None:
        return None
    kind = kind.lower()
    raw_language = obj.get("language")
    assumed = raw_language is None or (isinstance(raw_language, str) and not raw_language.strip())
    if assumed:
        language = scope.languages[0]
    elif isinstance(raw_language, str) and len(raw_language) <= 40:
        language = raw_language.strip().lower()
        language = LANGUAGE_ALIASES.get(language, language)
    else:
        return None
    supported = kind in scope.kinds and language in scope.languages
    return ScopeVerdict(supported, kind, language, reason, assumed)


# ------------------------------------------------------------ questions (FR-05)


@dataclass(frozen=True)
class Question:
    qid: str
    text: str
    why: str
    if_skipped: str  # the assumption written into the spec if the user skips it
    contradiction: bool = False


@dataclass(frozen=True)
class QuestionCheck:
    questions: tuple[Question, ...]
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems


def parse_questions(reply: str) -> QuestionCheck:
    """Read and check the questions session's reply (FR-05).

    At most five questions; each says what ARK assumes if it is skipped. If the
    reply lists contradictions in the brief, at least one question must be
    about them. Contradiction questions come first.
    """
    obj = extract_json_object(reply)
    if obj is None:
        return QuestionCheck((), ("the reply is not one JSON object",))
    problems: list[str] = []
    raw_contradictions = as_list(obj.get("contradictions", []))
    if raw_contradictions is None:
        problems.append("`contradictions` must be a list of strings")
        raw_contradictions = []
    contradictions = [c for c in raw_contradictions if isinstance(c, str) and c.strip()]
    items = as_list(obj.get("questions"))
    if items is None:
        return QuestionCheck((), (*problems, "`questions` must be a list"))
    if len(items) > MAX_QUESTIONS:
        problems.append(f"{len(items)} questions; at most {MAX_QUESTIONS} are allowed")
    parsed: list[Question] = []
    for index, item in enumerate(items[:MAX_QUESTIONS], start=1):
        entry = as_object(item)
        if entry is None:
            problems.append(f"question {index} is not an object")
            continue
        text = _text(entry, "text", MAX_QUESTION_CHARS)
        why = _text(entry, "why", MAX_QUESTION_CHARS) or ""
        if_skipped = _text(entry, "if_skipped", MAX_QUESTION_CHARS)
        if text is None:
            why_bad = text_problem(entry.get("text"), MAX_QUESTION_CHARS)
            problems.append(f"question {index}: `text` {why_bad}")
            continue
        if if_skipped is None:
            why_bad = text_problem(entry.get("if_skipped"), MAX_QUESTION_CHARS)
            problems.append(
                f"question {index}: `if_skipped` {why_bad} (what ARK assumes if it is skipped)"
            )
            continue
        flag = entry.get("contradiction", False)
        parsed.append(Question("", text, why, if_skipped, flag is True))
    if contradictions and not any(q.contradiction for q in parsed):
        problems.append("the brief has contradictions, but no question asks about them")
    ordered = sorted(parsed, key=lambda q: not q.contradiction)
    numbered = tuple(
        Question(f"q{i}", q.text, q.why, q.if_skipped, q.contradiction)
        for i, q in enumerate(ordered, start=1)
    )
    return QuestionCheck(numbered, tuple(problems))


@dataclass(frozen=True)
class Resolved:
    """One question after the user answered or skipped it."""

    question: Question
    answer: str | None  # None: skipped

    @property
    def assumption(self) -> str | None:
        if self.answer is not None:
            return None
        if self.question.contradiction:
            return f"ARK chose this reading: {self.question.if_skipped}"
        return self.question.if_skipped


def resolve_answers(
    questions: Sequence[Question], answers: Mapping[str, str]
) -> tuple[Resolved, ...]:
    """Pair each question with its answer; a blank or missing answer is a skip (FR-05)."""
    known = {q.qid for q in questions}
    unknown = sorted(set(answers) - known)
    if unknown:
        raise IntakeError("answers for unknown questions: " + ", ".join(unknown))
    out: list[Resolved] = []
    for q in questions:
        raw = answers.get(q.qid, "").replace("\r\n", "\n").strip()
        if len(raw) > MAX_ANSWER_CHARS:
            raise IntakeError(f"the answer to {q.qid} is longer than {MAX_ANSWER_CHARS} characters")
        out.append(Resolved(q, raw or None))
    return tuple(out)


def render_answers(resolved: Sequence[Resolved]) -> str:
    """The answers and assumptions as text for later sessions and the spec."""
    if not resolved:
        return "No clarifying questions were asked."
    lines: list[str] = []
    for r in resolved:
        lines.append(f"- {r.question.qid}: {r.question.text}")
        if r.answer is not None:
            lines.append(f"  Answer: {r.answer}")
        else:
            lines.append(f"  Skipped. Assumption: {r.assumption}")
    return "\n".join(lines)


def questions_to_json(questions: Sequence[Question]) -> str:
    return json.dumps(
        [
            {
                "qid": q.qid,
                "text": q.text,
                "why": q.why,
                "if_skipped": q.if_skipped,
                "contradiction": q.contradiction,
            }
            for q in questions
        ],
        ensure_ascii=False,
    )


def questions_from_json(raw: str) -> tuple[Question, ...]:
    """Questions as ARK stored them (trusted: ARK wrote this JSON)."""
    data = as_list(json.loads(raw))
    if data is None:
        raise ValueError("stored questions are not a list")
    out: list[Question] = []
    for item in data:
        entry = as_object(item)
        if entry is None:
            raise ValueError("stored question is not an object")
        out.append(
            Question(
                str(entry["qid"]),
                str(entry["text"]),
                str(entry.get("why", "")),
                str(entry["if_skipped"]),
                entry.get("contradiction") is True,
            )
        )
    return tuple(out)


__all__ = [
    "DEFAULT_DEPTH",
    "MAX_BRIEF_CHARS",
    "MAX_QUESTIONS",
    "MAX_RESEARCH_FILES",
    "MAX_RESEARCH_FILE_BYTES",
    "MAX_RESEARCH_TOTAL_BYTES",
    "IntakeError",
    "NewProject",
    "Question",
    "QuestionCheck",
    "ResearchDepth",
    "ResearchFile",
    "Resolved",
    "ScopeVerdict",
    "SupportedScope",
    "as_list",
    "as_object",
    "check_new_project",
    "extract_json_object",
    "judge_scope",
    "parse_questions",
    "questions_from_json",
    "questions_to_json",
    "render_answers",
    "resolve_answers",
]
