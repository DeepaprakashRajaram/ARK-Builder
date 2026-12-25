"""A valid research submission and its links, for the S4.2 tests."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ark.agent.tools import ToolDef
from ark.domain.research import PageRefused, PageResult, PageText
from ark.domain.values import (
    CheckOutcome,
    Finished,
    HealthReport,
    Listener,
    SessionEvent,
    SessionResult,
    SessionSpec,
    Usage,
)

POINT = 1_000_000

LINKS = (
    "https://pypi.org/project/click/",
    "https://docs.python.org/3/library/argparse.html",
    "https://github.com/pallets/click/issues",
    "https://example.org/blog/word-counting",
)


def submission(**changes: Any) -> dict[str, Any]:
    """A brief that passes `check_brief` when `LINKS` were seen."""
    brief: dict[str, Any] = {
        "summary": "A command-line word counter. It reads files and prints top words.",
        "answers": [
            {
                "question": "existing",
                "findings": [
                    {
                        "kind": "fact",
                        "text": "wc counts words but not frequencies.",
                        "sources": [LINKS[3]],
                    },
                    {"kind": "judgement", "text": "No exact existing tool fits."},
                ],
            },
            {
                "question": "libraries",
                "findings": [
                    {
                        "kind": "fact",
                        "text": "argparse is in the standard library.",
                        "sources": [LINKS[1]],
                    }
                ],
            },
            {
                "question": "maintenance",
                "findings": [
                    {
                        "kind": "fact",
                        "text": "click had a release this year.",
                        "sources": [LINKS[0]],
                    }
                ],
            },
            {
                "question": "pitfalls",
                "findings": [
                    {
                        "kind": "fact",
                        "text": "Unicode word splitting is tricky.",
                        "sources": [LINKS[2]],
                    }
                ],
            },
            {
                "question": "feasibility",
                "findings": [{"kind": "judgement", "text": "About 4 tasks."}],
            },
        ],
        "conflicts": [{"text": "Sources disagree on defaults.", "sources": [LINKS[0], LINKS[1]]}],
        "unknowns": [{"text": "Largest input size.", "would_settle": "ask the user"}],
        "verdict": "feasible",
        "verdict_reason": "Small, standard library only.",
    }
    out = copy.deepcopy(brief)
    out.update(changes)
    return out


@dataclass
class Step:
    """One scripted session: a text reply, links to report, submissions to send."""

    reply: str = ""
    links: Sequence[str] = ()
    submit: Sequence[dict[str, Any]] = ()
    reads: Sequence[str] = ()  # pages opened with read_page before submitting
    tool: str = "submit_research"  # which submit tool `submit` goes to
    result: SessionResult = field(default_factory=lambda: Finished(Usage(micropoints=POINT)))


class ScriptedRunner:
    """Plays one `Step`, calling the session's own `submit_research` like the model would."""

    def __init__(self, step: Step, tools: tuple[ToolDef, ...], log: list[SessionSpec]) -> None:
        self._step = step
        self._tools = {t.name: t for t in tools}
        self._log = log
        self.submit_replies: list[str] = []
        self.read_replies: list[str] = []

    def self_test(self) -> HealthReport:
        return HealthReport((CheckOutcome("scripted", True, ""),))

    def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
        self._log.append(spec)
        if self._step.links:
            on_event(
                SessionEvent("search_results", {"query": "q", "urls": "\n".join(self._step.links)})
            )
        for url in self._step.reads:
            self.read_replies.append(self._tools["read_page"].call({"url": url}).text)
        for sub in self._step.submit:
            out = self._tools[self._step.tool].call(sub)
            self.submit_replies.append(out.text)
        if self._step.reply:
            on_event(SessionEvent("text", {"text": self._step.reply}))
        return self._step.result

    def stop(self) -> None:
        pass


class FakePageReader:
    """`PageReader` that serves fixed pages; anything else is refused."""

    def __init__(self, pages: dict[str, str] | None = None) -> None:
        self.pages = dict(pages or {})
        self.calls: list[str] = []

    def read(self, url: str) -> PageResult:
        self.calls.append(url)
        text = self.pages.get(url)
        if text is None:
            return PageRefused(url, "HTTP 404: the page is missing or blocked")
        return PageText(url, url, 200, "text/html", "A page", text, ("https://next.example.org/",))
