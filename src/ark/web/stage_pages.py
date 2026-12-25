"""Dashboard pages for intake and research (S4.2): new project, questions, brief, decision.

Every piece of brief, model and web text goes through `safe_text`, so control
and direction characters show as markers (SEC-09). The research decision is
an ordinary approval: its form returns the hash of the brief ARK rendered.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping, Sequence
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import HTTP

from ark.app import ProjectOverview
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.intake import (
    DEFAULT_DEPTH,
    MAX_BRIEF_CHARS,
    MAX_RESEARCH_FILE_BYTES,
    MAX_RESEARCH_FILES,
    Question,
    ResearchDepth,
)
from ark.domain.research import DEPTH_LIMIT_POINTS
from ark.domain.run import RunState
from ark.domain.settings import KNOWN_MODELS, LIMIT_KEYS, ROLE_KEYS, WORKER_CHOICES
from ark.domain.usage_stats import by_stage, sessions
from ark.domain.values import ApprovalRecord

from .text import safe_text

#: The new-project form carries the brief and research files: allow more than
#: the 64 KB other forms get, but still a fixed amount.
MAX_NEW_PROJECT_BODY = 512 * 1024

_DEPTH_TEXT: Mapping[ResearchDepth, str] = {
    ResearchDepth.SKIP: "Skip research",
    ResearchDepth.QUICK: f"Quick (up to {DEPTH_LIMIT_POINTS[ResearchDepth.QUICK]} points)",
    ResearchDepth.STANDARD: f"Standard (up to {DEPTH_LIMIT_POINTS[ResearchDepth.STANDARD]} points)",
    ResearchDepth.DEEP: f"Deep (up to {DEPTH_LIMIT_POINTS[ResearchDepth.DEEP]} points)",
}


def _hidden(name: str, value: str) -> str:
    return f'<input type="hidden" name="{safe_text(name)}" value="{safe_text(value)}">'


def render_new_project_form(csrf_token: str) -> str:
    """FR-03 and FR-43: directory, brief (typed or a file), depth and research files."""
    options = "".join(
        f'<option value="{d.value}"{" selected" if d is DEFAULT_DEPTH else ""}>'
        f"{safe_text(_DEPTH_TEXT[d])}</option>"
        for d in ResearchDepth
    )
    return (
        "<h1>New project</h1>"
        '<div class="card">'
        '<form method="post" action="/projects/new" enctype="multipart/form-data">'
        + _hidden("csrf_token", csrf_token)
        + '<p><label>Name<br><input type="text" name="name" maxlength="100" required></label></p>'
        "<p><label>Directory (missing or empty; full path)<br>"
        '<input type="text" name="directory" size="60" required></label></p>'
        f"<p><label>Brief (up to {MAX_BRIEF_CHARS} characters)<br>"
        f'<textarea name="brief" rows="10" cols="80" maxlength="{MAX_BRIEF_CHARS}"></textarea>'
        "</label></p>"
        '<p><label>…or the brief from a file (.md or .txt)<br><input type="file" name="brief_file" '
        'accept=".md,.txt"></label></p>'
        f'<p><label>Research depth<br><select name="depth">{options}</select></label></p>'
        f"<p><label>Your own research files (up to {MAX_RESEARCH_FILES}, .md or .txt, "
        f"{MAX_RESEARCH_FILE_BYTES // 1000} KB in all)<br>"
        '<input type="file" name="research_files" accept=".md,.txt" multiple></label></p>'
        '<p><label><input type="checkbox" name="check_research_files" value="1" checked> '
        "Check my files' links and gaps first (a quick session; untick to use them as they are)"
        "</label></p>"
        '<p class="reason">Research sends search queries based on your brief to '
        "Claude's web search, and reads public web pages through ARK. It never "
        "contacts your own machine or local network, and it does not filter pages "
        "by topic.</p>"
        '<button type="submit">Create project</button>'
        "</form></div>"
    )


def parse_multipart(content_type: str, body: bytes) -> dict[str, list[tuple[str | None, bytes]]]:
    """Form fields of a `multipart/form-data` body: name -> [(file name or None, bytes)]."""
    if not content_type.lower().startswith("multipart/form-data"):
        raise ValueError("expected multipart/form-data")
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    message = BytesParser(policy=HTTP).parsebytes(head + body)
    if not message.is_multipart():
        raise ValueError("the form body is not multipart")
    fields: dict[str, list[tuple[str | None, bytes]]] = {}
    for part in message.iter_parts():
        if not isinstance(part, EmailMessage):
            continue
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or not name:
            continue
        payload = part.get_payload(decode=True)
        data = payload if isinstance(payload, bytes) else b""
        fields.setdefault(name, []).append((part.get_filename(), data))
    return fields


def first_text(fields: Mapping[str, list[tuple[str | None, bytes]]], name: str) -> str:
    values = fields.get(name) or []
    return values[0][1].decode("utf-8", errors="replace") if values else ""


def uploaded_files(
    fields: Mapping[str, list[tuple[str | None, bytes]]], name: str
) -> list[tuple[str, bytes]]:
    """Files under `name`, skipping the empty entry a browser sends when none was chosen."""
    return [(fname, data) for fname, data in fields.get(name, []) if fname]


def render_stage_card(overview: ProjectOverview, *, csrf_token: str) -> str:
    """Intake and research for a run that began with a brief."""
    view = overview.stage
    run = overview.latest_run
    if view is None or run is None:
        return ""
    rid_url = urllib.parse.quote(run.run_id, safe="")
    ver = str(run.version)
    facts = view.facts
    parts = [
        '<div class="card"><h2>Intake and research</h2>',
        f"<p>Research depth: <strong>{safe_text(facts.depth.value)}</strong>",
    ]
    if facts.research_files:
        names = ", ".join(f.name for f in facts.research_files)
        check = "checked first" if facts.check_research_files else "used as they are"
        parts.append(f" · Your files ({safe_text(check)}): {safe_text(names)}")
    parts.append("</p>")
    parts.append(f"<h3>Brief</h3><pre>{safe_text(facts.brief)}</pre>")
    if facts.scope is not None:
        what = "Supported" if facts.scope.supported else "Not supported"
        assumed = " (language assumed)" if facts.scope.language_assumed else ""
        parts.append(
            f"<p>Scope: <strong>{safe_text(what)}</strong>: {safe_text(facts.scope.kind)} in "
            f"{safe_text(facts.scope.language)}{safe_text(assumed)}. "
            f"{safe_text(facts.scope.reason)}</p>"
        )
    if view.can_answer and facts.questions is not None:
        parts.append(_questions_form(view.facts.questions or (), rid_url, ver, csrf_token))
    elif facts.answers_text is not None:
        parts.append(f"<h3>Answers and assumptions</h3><pre>{safe_text(facts.answers_text)}</pre>")
    if view.research_note:
        parts.append(f"<p>{safe_text(view.research_note)}</p>")
    if view.stage_note:
        parts.append(f"<p>{safe_text(view.stage_note)}</p>")
    buttons: list[str] = []
    busy = overview.is_running or overview.active_slot is not None
    if view.next_label is not None:
        disabled = " disabled" if busy else ""
        buttons.append(
            f'<form method="post" action="/runs/{rid_url}/advance">'
            + _hidden("csrf_token", csrf_token)
            + f'<button type="submit"{disabled}>{safe_text(view.next_label)}</button></form>'
        )
        buttons.append(
            f'<form method="post" action="/runs/{rid_url}/advance">'
            + _hidden("csrf_token", csrf_token)
            + _hidden("until_needed", "1")
            + f'<button type="submit"{disabled} title="Goes on step by step until a gate, '
            'a question, a pause or a failure needs you">Run until it needs me</button></form>'
        )
    if view.can_skip_research:
        buttons.append(
            f'<form method="post" action="/runs/{rid_url}/skip-research">'
            + _hidden("csrf_token", csrf_token)
            + _hidden("expected_version", ver)
            + '<button type="submit">Skip research</button></form>'
        )
    if buttons:
        parts.append(f'<div class="actions">{"".join(buttons)}</div>')
    if view.standing:
        parts.append("<h3>Where things stand</h3><ul>")
        parts += [f"<li>{safe_text(line)}</li>" for line in view.standing]
        parts.append("</ul>")
    if view.handover_label is not None:
        parts.append(
            f"<h3>Handover: {safe_text(view.handover_label)}</h3>"
            '<p class="reason">No person has reviewed this code. Running it on your machine '
            "is your decision. Each criterion's evidence is in the project's EVIDENCE.md.</p>"
        )
        rows = "".join(
            f"<tr><td>{safe_text(cid)}</td><td>{safe_text(status)}</td></tr>"
            for cid, status in (view.handover_statuses or {}).items()
        )
        parts.append(f"<table><tr><th>Criterion</th><th>Status</th></tr>{rows}</table>")
    if view.brief_markdown:
        verdict = view.brief_verdict or ""
        parts.append(
            f"<h3>Research brief ({safe_text(verdict)})</h3>"
            '<p class="reason">Model-written text from web sources; shown exactly, '
            "with hidden characters marked.</p>"
            f"<pre>{safe_text(view.brief_markdown)}</pre>"
        )
    parts.append("</div>")
    return "".join(parts)


def render_working_card(overview: ProjectOverview, *, csrf_token: str) -> str:
    """The step running now, so the page never looks stuck while ARK works."""
    working = overview.working
    run = overview.latest_run
    if working is None or run is None:
        return ""
    rid_url = urllib.parse.quote(run.run_id, safe="")
    mode = "until it needs you" if working.until_needed else "one step"
    stop = ""
    if working.until_needed and not working.stopping:
        stop = (
            f'<form method="post" action="/runs/{rid_url}/stop-after-step">'
            + _hidden("csrf_token", csrf_token)
            + '<button type="submit">Stop after this step</button></form>'
        )
    elif working.stopping:
        stop = "<p>Stopping after this step.</p>"
    return (
        '<div class="card working" id="working" data-working="1">'
        f"<h2>Working: {safe_text(working.doing)}</h2>"
        f"<p>Running {safe_text(mode)} · steps finished: <strong>{working.steps}</strong> · "
        f'this step began <time class="since" datetime="{safe_text(working.step_started)}">'
        f"{safe_text(working.step_started)}</time> · started "
        f"{safe_text(working.started)} (UTC)</p>"
        '<p class="reason">A step that uses Claude often takes 1 to 15 minutes. This page '
        "updates by itself; you can close it, ARK keeps working.</p>"
        f"{stop}</div>"
    )


def render_problem_card(overview: ProjectOverview) -> str:
    """The run's last problem, with a reference and a report to copy and send."""
    problem = overview.problem
    if problem is None:
        return ""
    return (
        '<div class="card fail-card">'
        f"<h2>Problem {safe_text(problem.problem_id)}</h2>"
        f"<p>While {safe_text(problem.doing)}: <strong>{safe_text(problem.kind)}</strong>: "
        f"{safe_text(problem.message)}</p>"
        '<p class="reason">Your run and its saved work are safe; ARK saves every change '
        "as it happens. Try the step again; if it fails again, copy the report below "
        "and paste it to Claude (or whoever helps you). It holds no code, brief or credential.</p>"
        f'<textarea class="report" readonly rows="10">{safe_text(overview.report)}</textarea>'
        "</div>"
    )


def render_attention_card(overview: ProjectOverview, *, csrf_token: str) -> str:
    """What a paused run needs from the user, with a button for each way on."""
    need = overview.attention
    run = overview.latest_run
    if not need.needed or run is None:
        return ""
    rid_url = urllib.parse.quote(run.run_id, safe="")
    ver = str(run.version)
    busy = " disabled" if overview.is_running or overview.active_slot is not None else ""
    reason = run.status.pause_reason
    parts = [
        '<div class="card attention"><h2>Needs you</h2>',
        f"<p><strong>Paused ({safe_text(reason.value if reason else '')})</strong>: "
        f"{safe_text(need.words)}</p>",
    ]
    if need.can_resume:
        parts.append(
            f'<form method="post" action="/runs/{rid_url}/resume-stage">'
            + _hidden("csrf_token", csrf_token)
            + _hidden("expected_version", ver)
            + f'<button type="submit"{busy}>Resume</button></form>'
        )
    for task in need.blocked:
        parts.append(f"<h3>Task {safe_text(task.task_id)}</h3>")
        parts.append(f"<pre>{safe_text(task.last_failure)}</pre>")
        guidance = (
            '<textarea name="guidance" rows="3" cols="70" placeholder="Optional: a hint for the '
            'next attempts, e.g. which file or approach to use"></textarea><br>'
        )
        if task.writing_tests:
            parts.append(
                f'<form method="post" action="/runs/{rid_url}/retry-tests">'
                + _hidden("csrf_token", csrf_token)
                + _hidden("task_id", task.task_id)
                + guidance
                + f'<button type="submit"{busy}>Write its tests again</button></form>'
            )
        else:
            parts.append(
                f"<p>It used {task.attempts} attempts.</p>"
                f'<form method="post" action="/runs/{rid_url}/unblock">'
                + _hidden("csrf_token", csrf_token)
                + _hidden("task_id", task.task_id)
                + guidance
                + f'<button type="submit"{busy}>Give it 3 more attempts</button></form>'
            )
        parts.append(
            f'<form method="post" action="/runs/{rid_url}/skip-task">'
            + _hidden("csrf_token", csrf_token)
            + _hidden("task_id", task.task_id)
            + f'<button type="submit"{busy}>Skip this task</button> '
            '<span class="reason">Tasks that need it are skipped too; the handover '
            "says so.</span></form>"
        )
    if need.dispute is not None:
        d = need.dispute
        parts.append(
            f"<h3>Disputed test in {safe_text(d.task_id)}: <code>{safe_text(d.test)}</code></h3>"
            f"<pre>{safe_text(d.reason)}</pre>"
            f'<form method="post" action="/runs/{rid_url}/dispute">'
            + _hidden("csrf_token", csrf_token)
            + _hidden("task_id", d.task_id)
            + _hidden("test", d.test)
            + '<textarea name="note" rows="2" cols="70" placeholder="Optional: why"></textarea><br>'
            + f'<button type="submit" name="decision" value="keep"{busy}>Keep the test</button> '
            + f'<button type="submit" name="decision" value="drop"{busy}>Drop the test</button>'
            + "</form>"
        )
    if need.package_retry:
        parts.append(
            f"<p>ARK could not resolve <code>{safe_text(need.package_retry)}</code>.</p>"
            f'<form method="post" action="/runs/{rid_url}/retry-package">'
            + _hidden("csrf_token", csrf_token)
            + f'<button type="submit"{busy}>Try the request again</button></form>'
        )
    parts.append("</div>")
    return "".join(parts)


def render_usage_card(overview: ProjectOverview) -> str:
    """B8: points and prompt-cache use by stage for the latest run ("" before any session)."""
    rows = by_stage(sessions(overview.events))
    if not rows or rows[-1].sessions == 0:
        return ""
    body = "".join(
        f"<tr><td>{safe_text(r.stage)}</td><td>{r.sessions}</td>"
        f"<td>{r.micropoints / 1_000_000:.1f}</td><td>{r.cache_ratio:.0%}</td>"
        f"<td>{r.capped}</td></tr>"
        for r in rows
    )
    return (
        '<div class="card"><h2>Usage by stage</h2>'
        '<p class="reason">Points each stage spent, and the share of its prompts the cache '
        "served (a higher share costs less).</p><table><thead><tr><th>Stage</th>"
        "<th>Sessions</th><th>Points</th><th>Cached</th><th>Capped</th></tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
    )


def render_reopen_card(overview: ProjectOverview, *, csrf_token: str) -> str:
    """B6: a finished project can be reopened with a new brief ("" until it is finished)."""
    run = overview.latest_run
    if run is None or run.status.state not in (RunState.COMPLETED, RunState.INCOMPLETE):
        return ""
    pid_url = urllib.parse.quote(overview.project.project_id, safe="")
    return (
        '<div class="card"><h2>Reopen with a new brief</h2>'
        '<p class="reason">Say what to add or change. ARK keeps everything it built: '
        "the earlier criteria and their tests stay, and you approve the new spec, design "
        "and plan as before.</p>"
        f'<form method="post" action="/projects/{pid_url}/reopen">'
        + _hidden("csrf_token", csrf_token)
        + '<label>New brief <textarea name="brief" rows="6" cols="70" required>'
        "</textarea></label> " + '<button type="submit">Reopen</button></form></div>'
    )


def render_settings_card(overview: ProjectOverview, *, csrf_token: str) -> str:
    """B3: the model per role and the worker count; the next session uses them."""
    settings = overview.settings
    pid_url = urllib.parse.quote(overview.project.project_id, safe="")
    current = settings.values()
    fields: list[str] = []
    for key, label in ROLE_KEYS:
        options = "".join(
            f'<option value="{safe_text(m)}"{" selected" if m == current[key] else ""}>'
            f"{safe_text(m)}</option>"
            for m in KNOWN_MODELS
        )
        fields.append(f'<label>{safe_text(label)} <select name="{key}">{options}</select></label> ')
    workers = "".join(
        f'<option value="{n}"{" selected" if n == settings.workers else ""}>{n}</option>'
        for n in WORKER_CHOICES
    )
    fields.append(f'<label>Workers <select name="workers">{workers}</select></label> ')
    fields.append("<h3>Limits</h3>")
    for key, label, _, low, high in LIMIT_KEYS:
        fields.append(
            f"<label>{safe_text(label)} "
            f'<input type="number" name="{key}" value="{safe_text(current[key])}" '
            f'min="{low}" max="{high}" step="1"></label> '
        )
    return (
        '<div class="card"><h2>Models and workers</h2>'
        '<p class="reason">A change applies from the next session. With 2 or 3 workers, '
        "ARK writes the tests of the next ready tasks while one task builds; builds "
        "stay one at a time. 100 points are about one US dollar of usage at API prices. "
        "The build keeps the limits you approved with the plan; a plan waiting at the "
        "gate is shown again with new limits.</p>"
        f'<form method="post" action="/projects/{pid_url}/settings">'
        + _hidden("csrf_token", csrf_token)
        + "".join(fields)
        + '<button type="submit">Save</button></form></div>'
    )


def _questions_form(questions: Sequence[Question], rid_url: str, ver: str, csrf_token: str) -> str:
    items: list[str] = []
    for q in questions:
        tag = " (the brief contradicts itself here)" if q.contradiction else ""
        items.append(
            f"<p><label><strong>{safe_text(q.text)}</strong>{safe_text(tag)}<br>"
            f'<span class="reason">{safe_text(q.why)} If skipped: '
            f"{safe_text(q.if_skipped)}</span><br>"
            f'<textarea name="answer_{safe_text(q.qid)}" rows="2" cols="80"></textarea>'
            "</label></p>"
        )
    return (
        "<h3>Clarifying questions</h3>"
        '<p class="reason">Leave any blank to skip it; ARK then uses the assumption shown.</p>'
        f'<form method="post" action="/runs/{rid_url}/answers">'
        + _hidden("csrf_token", csrf_token)
        + _hidden("expected_version", ver)
        + "".join(items)
        + '<button type="submit">Send answers</button></form>'
    )


def decision_labels(approval: ApprovalRecord) -> tuple[tuple[Decision, str], ...]:
    """Button labels for an approval; a research decision is continue, change or stop."""
    if approval.kind is ApprovalKind.RESEARCH:
        return (
            (Decision.APPROVE, "Continue"),
            (Decision.REQUEST_CHANGES, "Change and research again"),
            (Decision.STOP, "Stop the project"),
        )
    return (
        (Decision.APPROVE, "Approve"),
        (Decision.REQUEST_CHANGES, "Request Changes"),
        (Decision.STOP, "Stop"),
    )


_SECTION = re.compile(r"^===== (.+) =====$", re.M)


def render_approval_text(text: str) -> str:
    """An approval's text: one section per document, the first open, the rest folded.

    The direction gate puts ARK's gate note (what changed, warnings, review)
    first, so the user reads the differences before the full documents (FR-09).
    Text without section markers is shown as it is.
    """
    marks = list(_SECTION.finditer(text))
    if not marks:
        return f"<pre>{safe_text(text)}</pre>"
    parts: list[str] = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[mark.end() : end].strip("\n")
        opened = " open" if i == 0 else ""
        parts.append(
            f"<details{opened}><summary>{safe_text(mark.group(1))}</summary>"
            f"<pre>{safe_text(body)}</pre></details>"
        )
    return "".join(parts)


__all__ = [
    "MAX_NEW_PROJECT_BODY",
    "decision_labels",
    "first_text",
    "parse_multipart",
    "render_approval_text",
    "render_new_project_form",
    "render_stage_card",
    "uploaded_files",
]
