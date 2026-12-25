"""Research: depth limits, the brief's shape and its checks (S4.2).

PRD FR-43 and FR-44; ARCHITECTURE §5.2; ADR-016. Pure functions only.

The research session submits a structured brief. Code checks its shape: the
five questions are all answered, every fact has a link that came from this
session's own searches (or the user's files), conflicts name both sides and
the verdict has its reason. ARK, not the model, stamps the date each link was
read and renders the brief. Code cannot tell whether a link *supports* its
claim; a hand-checked sample at each benchmark measures that.
"""

from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from .intake import ResearchDepth, as_list, as_object, text_problem

POINT = 1_000_000  # micropoints

#: FR-43: the most each depth may use, in points.
DEPTH_LIMIT_POINTS: Mapping[ResearchDepth, int] = {
    ResearchDepth.QUICK: 20,
    ResearchDepth.STANDARD: 60,
    ResearchDepth.DEEP: 150,
}
#: The session cap leaves room for the one turn the SDK can run past it
#: (ARCHITECTURE §7.6), so the depth limit itself is never passed.
TURN_MARGIN_POINTS = 3
#: Turns per depth; ARCHITECTURE §7.5 caps any session at 60.
DEPTH_MAX_TURNS: Mapping[ResearchDepth, int] = {
    ResearchDepth.QUICK: 20,
    ResearchDepth.STANDARD: 40,
    ResearchDepth.DEEP: 60,
}
#: Guidance only, given to the model: roughly how many searches fit each depth.
DEPTH_SEARCHES: Mapping[ResearchDepth, int] = {
    ResearchDepth.QUICK: 6,
    ResearchDepth.STANDARD: 18,
    ResearchDepth.DEEP: 45,
}

MAX_TEXT_CHARS = 1_200
MAX_FINDINGS = 80
MAX_SOURCES_PER_ITEM = 5
MAX_URL_CHARS = 2_048


def depth_limit_micropoints(depth: ResearchDepth) -> int:
    return DEPTH_LIMIT_POINTS[depth] * POINT


def depth_session_cap(depth: ResearchDepth) -> int:
    """The cap given to the session: the depth limit less one turn's margin."""
    limit = DEPTH_LIMIT_POINTS[depth]
    margin = max(TURN_MARGIN_POINTS, limit // 10)
    return (limit - margin) * POINT


class QuestionKey(StrEnum):
    """ARCHITECTURE §5.2: the five research questions, in order."""

    EXISTING = "existing"
    LIBRARIES = "libraries"
    MAINTENANCE = "maintenance"
    PITFALLS = "pitfalls"
    FEASIBILITY = "feasibility"


QUESTION_TITLES: Mapping[QuestionKey, str] = {
    QuestionKey.EXISTING: "What already exists?",
    QuestionKey.LIBRARIES: "Which libraries fit?",
    QuestionKey.MAINTENANCE: "Are they maintained?",
    QuestionKey.PITFALLS: "What commonly goes wrong?",
    QuestionKey.FEASIBILITY: "Is it feasible within ARK's scope?",
}


class Verdict(StrEnum):
    FEASIBLE = "feasible"
    DOUBTFUL = "doubtful"
    ALREADY_SOLVED = "already_solved"


class FindingKind(StrEnum):
    FACT = "fact"  # needs a link
    JUDGEMENT = "judgement"  # ARK's inference; a link is optional


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    text: str
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Answer:
    question: QuestionKey
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class Conflict:
    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Unknown:
    text: str
    would_settle: str


@dataclass(frozen=True)
class ExistingTool:
    name: str
    source: str


@dataclass(frozen=True)
class ResearchBrief:
    summary: str
    answers: tuple[Answer, ...]
    conflicts: tuple[Conflict, ...]
    unknowns: tuple[Unknown, ...]
    verdict: Verdict
    verdict_reason: str
    existing_tool: ExistingTool | None = None

    def links(self) -> tuple[str, ...]:
        """Every link the brief cites, in order of first use."""
        found: list[str] = []
        for a in self.answers:
            for f in a.findings:
                found.extend(f.sources)
        for c in self.conflicts:
            found.extend(c.sources)
        if self.existing_tool is not None:
            found.append(self.existing_tool.source)
        return tuple(dict.fromkeys(found))

    def facts(self) -> tuple[tuple[QuestionKey, Finding], ...]:
        return tuple(
            (a.question, f) for a in self.answers for f in a.findings if f.kind is FindingKind.FACT
        )


@dataclass(frozen=True)
class BriefCheck:
    brief: ResearchBrief | None
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.brief is not None and not self.problems


# ------------------------------------------------------------------ links


_PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp")


def link_problem(url: str) -> str | None:
    """Why `url` cannot be a source link, or None if it can.

    Only public http(s) addresses: no credentials, no IP literals, no local
    names, no spaces or control characters.
    """
    if len(url) > MAX_URL_CHARS:
        return "the link is too long"
    if any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch) == "Cf"
        for ch in url
    ):
        return "the link has spaces or control characters"
    if not url.isascii():
        return "the link has non-ASCII characters; give it percent-encoded"
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        _ = parts.port
    except ValueError:
        return "the link cannot be parsed"
    if parts.scheme not in ("http", "https"):
        return "only http and https links are allowed"
    if parts.username is not None or parts.password is not None:
        return "links with a user name or password are not allowed"
    try:
        ipaddress.ip_address(host or "")
    except ValueError:
        pass
    else:
        return "links to an IP address are not allowed"
    if not host or "." not in host:
        return "the link has no public host name"
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        return "links to local or private names are not allowed"
    return None


def normalize_link(url: str) -> str:
    """Compare links without case in scheme and host, a fragment or a trailing slash."""
    parts = urllib.parse.urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    path = parts.path.rstrip("/")
    scheme = "https" if parts.scheme.lower() in ("http", "https") else parts.scheme.lower()
    return urllib.parse.urlunsplit((scheme, netloc, path, parts.query, ""))


_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'`)\]]+")


def links_in_text(text: str) -> tuple[str, ...]:
    """http(s) links written in a text, e.g. the user's own research files."""
    return tuple(dict.fromkeys(m.group(0).rstrip(".,;:") for m in _URL_IN_TEXT.finditer(text)))


def address_problem(address: str) -> str | None:
    """Why the page reader must not connect to this IP address, or None if it may.

    Only globally routable addresses: never this machine, the local network,
    link-local (cloud metadata), carrier-grade NAT, multicast or reserved
    ranges, including IPv4 addresses hidden inside IPv6 forms.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "not an IP address"
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        for embedded in (ip.ipv4_mapped, ip.sixtofour):
            if embedded is not None:
                candidates.append(embedded)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
    for cand in candidates:
        if not cand.is_global or cand.is_multicast:
            return f"{cand} is not a public internet address"
    return None


# ------------------------------------------------------------------ page reading


@dataclass(frozen=True)
class PageText:
    """A page the reader fetched, as plain text. Its text is untrusted data."""

    url: str  # what was asked for
    final_url: str  # after redirects
    status: int
    content_type: str
    title: str
    text: str
    links: tuple[str, ...] = ()
    truncated: bool = False
    tls_verified: bool = True  # False: read over HTTPS whose certificate chain did not verify


@dataclass(frozen=True)
class PageRefused:
    """The reader did not return the page, and why (a result, not an error)."""

    url: str
    reason: str


PageResult = PageText | PageRefused


# ------------------------------------------------------------------ parsing


def _clean(value: object, limit: int = MAX_TEXT_CHARS) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and len(text) <= limit else None


def _sources(value: object, where: str, problems: list[str]) -> tuple[str, ...]:
    if value is None:
        return ()
    items = as_list(value)
    if items is None or not all(isinstance(s, str) for s in items):
        problems.append(f"{where}: `sources` must be a list of links")
        return ()
    links = tuple(str(s).strip() for s in items)
    if len(links) > MAX_SOURCES_PER_ITEM:
        problems.append(f"{where}: at most {MAX_SOURCES_PER_ITEM} links")
    return links[:MAX_SOURCES_PER_ITEM]


def parse_brief(raw: Mapping[str, object]) -> BriefCheck:
    """Read a submitted brief. Shape problems are listed; links are checked by `check_brief`."""
    problems: list[str] = []
    summary = _clean(raw.get("summary"))
    if summary is None:
        problems.append(f"`summary` {text_problem(raw.get('summary'), MAX_TEXT_CHARS)}")
    answers: list[Answer] = []
    seen: set[QuestionKey] = set()
    total = 0
    for i, item in enumerate(as_list(raw.get("answers")) or [], start=1):
        entry = as_object(item)
        try:
            key = QuestionKey(str(entry.get("question"))) if entry is not None else None
        except ValueError:
            key = None
        if entry is None or key is None:
            problems.append(f"answer {i}: `question` must be one of the five question keys")
            continue
        if key in seen:
            problems.append(f"question {key} is answered twice")
            continue
        seen.add(key)
        findings: list[Finding] = []
        for j, f_item in enumerate(as_list(entry.get("findings")) or [], start=1):
            where = f"{key} finding {j}"
            f_entry = as_object(f_item)
            if f_entry is None:
                problems.append(f"{where}: not an object")
                continue
            try:
                kind = FindingKind(str(f_entry.get("kind")))
            except ValueError:
                problems.append(f"{where}: `kind` must be fact or judgement")
                continue
            text = _clean(f_entry.get("text"))
            if text is None:
                problems.append(
                    f"{where}: `text` {text_problem(f_entry.get('text'), MAX_TEXT_CHARS)}"
                )
                continue
            findings.append(Finding(kind, text, _sources(f_entry.get("sources"), where, problems)))
        total += len(findings)
        if not findings:
            problems.append(f"question {key} has no findings")
        answers.append(Answer(key, tuple(findings)))
    missing = [k.value for k in QuestionKey if k not in seen]
    if missing:
        problems.append("questions not answered: " + ", ".join(missing))
    if total > MAX_FINDINGS:
        problems.append(f"{total} findings; at most {MAX_FINDINGS}")
    conflicts: list[Conflict] = []
    for i, item in enumerate(as_list(raw.get("conflicts", [])) or [], start=1):
        entry = as_object(item)
        text = _clean(entry.get("text")) if entry is not None else None
        if entry is None or text is None:
            why = text_problem((entry or {}).get("text"), MAX_TEXT_CHARS) or "is missing"
            problems.append(f"conflict {i}: `text` {why}")
            continue
        conflicts.append(Conflict(text, _sources(entry.get("sources"), f"conflict {i}", problems)))
    unknowns: list[Unknown] = []
    for i, item in enumerate(as_list(raw.get("unknowns", [])) or [], start=1):
        entry = as_object(item)
        text = _clean(entry.get("text")) if entry is not None else None
        if entry is None or text is None:
            why = text_problem((entry or {}).get("text"), MAX_TEXT_CHARS) or "is missing"
            problems.append(f"unknown {i}: `text` {why}")
            continue
        unknowns.append(Unknown(text, _clean(entry.get("would_settle")) or ""))
    try:
        verdict: Verdict | None = Verdict(str(raw.get("verdict")))
    except ValueError:
        verdict = None
        problems.append("`verdict` must be feasible, doubtful or already_solved")
    reason = _clean(raw.get("verdict_reason"))
    if reason is None:
        why = text_problem(raw.get("verdict_reason"), MAX_TEXT_CHARS)
        problems.append(f"`verdict_reason` {why}")
    tool: ExistingTool | None = None
    tool_raw = raw.get("existing_tool")
    if tool_raw is not None:
        entry = as_object(tool_raw)
        name = _clean(entry.get("name"), 200) if entry is not None else None
        source = _clean(entry.get("source"), MAX_URL_CHARS) if entry is not None else None
        if name is None or source is None:
            problems.append("`existing_tool` needs a `name` and a `source` link")
        else:
            tool = ExistingTool(name, source)
    if verdict is Verdict.ALREADY_SOLVED and tool is None and tool_raw is None:
        problems.append("an already_solved verdict must name the `existing_tool`")
    if verdict is None or summary is None or reason is None:
        return BriefCheck(None, tuple(problems))
    brief = ResearchBrief(
        summary,
        tuple(sorted(answers, key=lambda a: list(QuestionKey).index(a.question))),
        tuple(conflicts),
        tuple(unknowns),
        verdict,
        reason,
        tool,
    )
    return BriefCheck(brief, tuple(problems))


def check_brief(
    raw: Mapping[str, object],
    seen_links: Iterable[str],
    read_links: Iterable[str] | None = None,
) -> BriefCheck:
    """Parse and check a submitted brief against FR-44.

    `seen_links` are the links this session's searches returned, pages it
    read, plus links in the user's own research files. A cited link must be
    one of them, so a remembered or invented link is refused.

    `read_links`, when the session can read pages, are the pages it actually
    read (and the user's files' links). Every fact must then cite at least
    one of them: a fact rests on a page the model read, not a search snippet.
    """
    parsed = parse_brief(raw)
    brief = parsed.brief
    problems = list(parsed.problems)
    if brief is None:
        return BriefCheck(None, tuple(problems))
    seen = {normalize_link(u) for u in seen_links if link_problem(u) is None}
    read = None if read_links is None else {normalize_link(u) for u in read_links}
    if read is not None:
        seen |= read
    for key, finding in brief.facts():
        if not finding.sources:
            problems.append(f"{key}: a fact has no link: {finding.text[:80]!r}")
        elif read is not None and not any(normalize_link(u) in read for u in finding.sources):
            problems.append(
                f"{key}: read a cited page with read_page before stating this as a fact, "
                f"or make it a judgement: {finding.text[:80]!r}"
            )
    for conflict in brief.conflicts:
        if len(conflict.sources) < 2:
            problems.append(f"a conflict needs a link for each side: {conflict.text[:80]!r}")
    for url in brief.links():
        problem = link_problem(url)
        if problem is not None:
            problems.append(f"{url[:120]!r}: {problem}")
        elif normalize_link(url) not in seen:
            problems.append(
                f"{url[:120]!r} did not come from your searches or the user's files; "
                "cite only links you were shown"
            )
    return BriefCheck(brief, tuple(dict.fromkeys(problems)))


# ------------------------------------------------------------------ storing and showing


def brief_to_json(brief: ResearchBrief) -> str:
    return json.dumps(
        {
            "summary": brief.summary,
            "answers": [
                {
                    "question": a.question.value,
                    "findings": [
                        {"kind": f.kind.value, "text": f.text, "sources": list(f.sources)}
                        for f in a.findings
                    ],
                }
                for a in brief.answers
            ],
            "conflicts": [{"text": c.text, "sources": list(c.sources)} for c in brief.conflicts],
            "unknowns": [{"text": u.text, "would_settle": u.would_settle} for u in brief.unknowns],
            "verdict": brief.verdict.value,
            "verdict_reason": brief.verdict_reason,
            "existing_tool": (
                None
                if brief.existing_tool is None
                else {"name": brief.existing_tool.name, "source": brief.existing_tool.source}
            ),
        },
        ensure_ascii=False,
    )


def brief_from_json(raw: str) -> ResearchBrief:
    """A brief ARK stored after it passed `check_brief`."""
    obj = as_object(json.loads(raw))
    if obj is None:
        raise ValueError("stored brief is not an object")
    parsed = parse_brief(obj)
    if parsed.brief is None:
        raise ValueError("stored brief does not parse: " + "; ".join(parsed.problems))
    return parsed.brief


def needs_decision(brief: ResearchBrief) -> bool:
    """FR-44: ask before any design work unless the brief is feasible and not solved."""
    return brief.verdict is not Verdict.FEASIBLE


_VERDICT_TEXT: Mapping[Verdict, str] = {
    Verdict.FEASIBLE: "Feasible",
    Verdict.DOUBTFUL: "Doubtful",
    Verdict.ALREADY_SOLVED: "Already solved by an existing tool",
}


def render_brief(
    brief: ResearchBrief,
    *,
    read_on: date,
    depth: ResearchDepth,
    opened: Iterable[str] | None = None,
) -> str:
    """The research brief as Markdown, rendered by ARK (FR-44).

    Facts and judgement are in separate lists. Each link carries the date it
    was read, which is the date of the session that found it. With `opened`
    (the pages the session read), a link it only saw in search results says so.
    """
    day = read_on.isoformat()
    read_set = None if opened is None else {normalize_link(u) for u in opened}

    def when(url: str) -> str:
        if read_set is None or normalize_link(url) in read_set:
            return f"read {day}"
        return f"search result only, seen {day}"

    numbers = {url: i for i, url in enumerate(brief.links(), start=1)}

    def refs(sources: Sequence[str]) -> str:
        return "".join(f" [{numbers[s]}]" for s in sources if s in numbers)

    lines = [
        "# Research brief",
        "",
        f"Depth: {depth.value} · Read on: {day}",
        "",
        f"**Verdict: {_VERDICT_TEXT[brief.verdict]}.** {brief.verdict_reason}",
    ]
    if brief.existing_tool is not None:
        tool = brief.existing_tool
        lines.append(f"Existing tool: {tool.name}{refs([tool.source])}")
    lines += ["", "## Brief", "", brief.summary]
    for answer in brief.answers:
        lines += ["", f"## {QUESTION_TITLES[answer.question]}", ""]
        facts = [f for f in answer.findings if f.kind is FindingKind.FACT]
        views = [f for f in answer.findings if f.kind is FindingKind.JUDGEMENT]
        if facts:
            lines.append("Facts:")
            lines += [f"- {f.text}{refs(f.sources)}" for f in facts]
        if views:
            if facts:
                lines.append("")
            lines.append("Judgement:")
            lines += [f"- {f.text}{refs(f.sources)}" for f in views]
    lines += ["", "## Conflicting sources", ""]
    lines += [f"- {c.text}{refs(c.sources)}" for c in brief.conflicts] or ["- None found."]
    lines += ["", "## Unanswered questions", ""]
    lines += [
        f"- {u.text}" + (f" (would settle it: {u.would_settle})" if u.would_settle else "")
        for u in brief.unknowns
    ] or ["- None."]
    lines += ["", "## Sources", ""]
    lines += [f"{n}. {url} ({when(url)})" for url, n in numbers.items()] or ["None."]
    return "\n".join(lines) + "\n"


__all__ = [
    "DEPTH_LIMIT_POINTS",
    "DEPTH_MAX_TURNS",
    "DEPTH_SEARCHES",
    "QUESTION_TITLES",
    "Answer",
    "BriefCheck",
    "Conflict",
    "ExistingTool",
    "Finding",
    "FindingKind",
    "PageRefused",
    "PageResult",
    "PageText",
    "QuestionKey",
    "ResearchBrief",
    "Unknown",
    "Verdict",
    "address_problem",
    "brief_from_json",
    "brief_to_json",
    "check_brief",
    "depth_limit_micropoints",
    "depth_session_cap",
    "link_problem",
    "links_in_text",
    "needs_decision",
    "normalize_link",
    "parse_brief",
    "render_brief",
]
