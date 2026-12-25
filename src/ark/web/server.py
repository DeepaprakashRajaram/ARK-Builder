"""Local dashboard HTTP server with SEC-19 and SEC-20 controls (S1.7, ARCHITECTURE §8.4)."""

from __future__ import annotations

import http.cookies
import json
import secrets
import socket
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ark.app import ActionState, ConflictChoice, DashboardService, ProjectOverview, UserResolution
from ark.app.problems import log_problem, problem_from, problem_report
from ark.app.repair import DisputeDecision
from ark.domain.approvals import Decision
from ark.domain.errors import DomainError, StaleApproval, StaleState
from ark.domain.ids import ApprovalId, CommitId, ProjectId, RunId, StateVersion, TaskId
from ark.domain.intake import IntakeError, check_new_project
from ark.domain.recovery import RecoveryActionKind
from ark.domain.settings import LIMIT_KEYS
from ark.domain.values import ForgetPreview

from .stage_pages import (
    MAX_NEW_PROJECT_BODY,
    decision_labels,
    first_text,
    parse_multipart,
    render_approval_text,
    render_attention_card,
    render_new_project_form,
    render_problem_card,
    render_reopen_card,
    render_settings_card,
    render_stage_card,
    render_usage_card,
    render_working_card,
    uploaded_files,
)
from .text import safe_text

_CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "connect-src 'self'; "
    "img-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)

_APP_CSS = """\
body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 960px; color: #1b1f23; }
header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  border-bottom: 1px solid #d0d7de;
  padding-bottom: .75rem;
  margin-bottom: 1.5rem;
}
nav a { margin-left: 1rem; color: #0969da; text-decoration: none; }
.card { border: 1px solid #d0d7de; border-radius: 6px; padding: 1rem; margin-bottom: 1rem; }
.badge {
  display: inline-block;
  padding: .15rem .5rem;
  border-radius: 4px;
  background: #eaeef2;
  font-size: .85rem;
}
.ok { background: #dafbe1; color: #116329; }
.fail { background: #ffebe9; color: #82071e; }
.actions { display: flex; flex-wrap: wrap; gap: .75rem; align-items: center; }
.action-item { display: flex; flex-direction: column; gap: .25rem; }
.reason { font-size: .8rem; color: #57606a; }
button { padding: .45rem .85rem; cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: .55; }
pre { background: #f6f8fa; padding: .75rem; overflow-x: auto; border-radius: 4px; }
.working { border-color: #0969da; background: #f0f6ff; }
.working h2::before { content: "\25CF  "; color: #0969da; animation: blink 1.2s infinite; }
@keyframes blink { 50% { opacity: .2; } }
.attention { border-color: #bf8700; background: #fff8c5; }
.fail-card { border-color: #cf222e; background: #fff5f5; }
.report { width: 100%; font-family: monospace; font-size: .8rem; }
.hint { color: #57606a; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; border-bottom: 1px solid #eaeef2; padding: .4rem .5rem; }
"""

_APP_JS = """\
(() => {
  const list = document.getElementById('activity');
  if (!list) return;
  const runId = list.getAttribute('data-run-id');
  const initialCount = Number(list.getAttribute('data-count') || '0');
  if (!runId) return;
  const url = '/events?run_id=' + encodeURIComponent(runId) + '&since=' + initialCount;
  const es = new EventSource(url);
  const typing = () => {
    const el = document.activeElement;
    return !!el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.tagName === 'SELECT');
  };
  let pending = null;
  const refreshSoon = () => {
    if (pending) return;
    pending = setTimeout(() => {
      pending = null;
      if (typing()) { refreshSoon(); return; }
      window.location.reload();
    }, 3000);
  };
  es.onmessage = (ev) => {
    try {
      const item = JSON.parse(ev.data);
      const li = document.createElement('li');
      li.textContent = item.kind + ' ' + item.payload;
      list.appendChild(li);
      refreshSoon();
    } catch (_e) {}
  };
  const working = document.getElementById('working');
  if (working) {
    // Elapsed time for the running step, and a look every 20 s even without news.
    const since = working.querySelector('time.since');
    const tick = () => {
      if (!since) return;
      const t0 = Date.parse(since.getAttribute('datetime'));
      const s = Math.max(0, Math.round((Date.now() - t0) / 1000));
      since.textContent = Math.floor(s / 60) + ' min ' + (s % 60) + ' s ago';
    };
    tick();
    setInterval(tick, 1000);
    setInterval(() => { if (!typing()) window.location.reload(); }, 20000);
  }
  for (const box of document.querySelectorAll('textarea.report')) {
    box.addEventListener('focus', () => box.select());
  }
})();
"""


#: What the user can do about each error page, in plain words.
_ERROR_HINTS: dict[int, str] = {
    401: (
        "Open the dashboard with the link `uv run ark dashboard` printed in its terminal; "
        "each link works once. If you lost it, stop ARK there (Ctrl+C) and start it again."
    ),
    403: "This page came from an earlier ARK start. Open the dashboard link again.",
    409: (
        "The run changed since this page was shown, or this step does not apply now. "
        "Go back and reload the page to see where it stands."
    ),
    400: "Something you entered was not accepted; go back and check it.",
}
#: POST /runs/<run>/<action> routes for a paused run's decisions.
_RUN_ACTIONS = frozenset(
    {"stop-after-step", "unblock", "skip-task", "retry-tests", "dispute", "retry-package"}
)


def _run_action(path: str) -> tuple[RunId, str] | None:
    if not path.startswith("/runs/"):
        return None
    raw, _, action = path.removeprefix("/runs/").rpartition("/")
    if not raw or action not in _RUN_ACTIONS:
        return None
    return RunId(urllib.parse.unquote(raw)), action


LINGER_SECONDS = 1.0
LINGER_BYTES = 1024 * 1024


def _linger_close(conn: socket.socket) -> None:
    """Finish sending, then discard unread input briefly (bounded) before the close."""
    try:
        conn.shutdown(socket.SHUT_WR)
        deadline = time.monotonic() + LINGER_SECONDS
        drained = 0
        while drained < LINGER_BYTES:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            conn.settimeout(left)
            chunk = conn.recv(65536)
            if not chunk:
                break
            drained += len(chunk)
    except OSError:
        pass


def _render_layout(title: str, body: str) -> bytes:
    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"<title>{safe_text(title)} — ARK Dashboard</title>\n"
        '<link rel="stylesheet" href="/app.css">\n'
        "</head>\n"
        "<body>\n"
        "<header>\n"
        "<strong>ARK-Builder</strong>\n"
        '<nav><a href="/">Projects</a><a href="/health">Health</a></nav>\n'
        "</header>\n"
        f"{body}\n"
        '<script src="/app.js"></script>\n'
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def _render_action_button(
    action: ActionState,
    *,
    post_url: str,
    csrf_token: str,
    extra_fields: dict[str, str] | None = None,
) -> str:
    disabled_attr = "" if action.enabled else " disabled"
    fields = "".join(
        f'<input type="hidden" name="{safe_text(k)}" value="{safe_text(v)}">'
        for k, v in (extra_fields or {}).items()
    )
    reason_html = (
        f'<span class="reason">{safe_text(action.disabled_reason)}</span>'
        if not action.enabled and action.disabled_reason
        else ""
    )
    return (
        '<div class="action-item">'
        f'<form method="post" action="{safe_text(post_url)}">'
        f'<input type="hidden" name="csrf_token" value="{safe_text(csrf_token)}">'
        f"{fields}"
        f'<button type="submit"{disabled_attr}>{safe_text(action.label)}</button>'
        "</form>"
        f"{reason_html}"
        "</div>"
    )


def _render_projects_page(service: DashboardService) -> bytes:
    projects = service.list_projects()
    health = service.health_check()
    slot = service.active_slot()
    queue = service.queue_snapshot()
    badge_cls = "ok" if health.ok else "fail"
    badge_txt = "Healthy" if health.ok else "Unhealthy"
    slot_html = (
        f'<div class="card"><p>Active slot: <code>{safe_text(slot.project_id)}</code> '
        f"(run <code>{safe_text(slot.run_id)}</code>)</p>"
        if slot is not None
        else '<div class="card"><p>Active slot: <em>idle</em></p>'
    )
    if queue:
        q_items = "".join(
            f"<li>{safe_text(q.project_id)} ({safe_text(q.kind)})</li>" for q in queue
        )
        slot_html += f"<p>Queue:</p><ol>{q_items}</ol>"
    slot_html += "</div>"
    rows: list[str] = []
    for p in projects:
        pid_url = urllib.parse.quote(p.project_id, safe="")
        rows.append(
            "<tr>"
            f'<td><a href="/projects/{pid_url}">{safe_text(p.name)}</a></td>'
            f"<td><code>{safe_text(p.project_id)}</code></td>"
            f"<td><code>{safe_text(p.path)}</code></td>"
            "</tr>"
        )
    table_body = "".join(rows) if rows else '<tr><td colspan="3">No projects registered.</td></tr>'
    body = (
        f'<h1>Projects <span class="badge {badge_cls}">{badge_txt}</span></h1>'
        '<p><a href="/new">New project</a></p>'
        f"{slot_html}"
        '<div class="card">'
        "<table>"
        "<thead><tr><th>Name</th><th>ID</th><th>Path</th></tr></thead>"
        f"<tbody>{table_body}</tbody>"
        "</table>"
        "</div>"
    )
    return _render_layout("Projects", body)


def _render_health_page(service: DashboardService) -> bytes:
    report = service.health_check()
    rows = "".join(
        "<tr>"
        f"<td>{safe_text(c.name)}</td>"
        f'<td><span class="badge {"ok" if c.ok else "fail"}">'
        f"{'OK' if c.ok else 'FAIL'}</span></td>"
        f"<td>{safe_text(c.detail)}</td>"
        "</tr>"
        for c in report.checks
    )
    body = (
        "<h1>System Health</h1>"
        '<div class="card"><table>'
        "<thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>"
        f"<tbody>{rows}</tbody>"
        "</table></div>"
    )
    return _render_layout("Health", body)


def _render_forget_card(preview: ForgetPreview, *, csrf_token: str) -> str:
    pid_url = urllib.parse.quote(preview.project_id, safe="")
    return (
        '<div class="card"><h2>Forget Project</h2>'
        f"<p>Removes ARK records only (folder <code>{safe_text(preview.path)}</code> "
        "is never deleted): "
        f"{preview.runs} run(s), {preview.tasks} task(s), "
        f"{preview.events} event(s), {preview.approvals} approval(s).</p>"
        f'<form method="post" action="/projects/{pid_url}/forget">'
        f'<input type="hidden" name="csrf_token" value="{safe_text(csrf_token)}">'
        '<button type="submit">Forget Project</button>'
        "</form></div>"
    )


def _render_project_page(
    overview: ProjectOverview,
    *,
    csrf_token: str,
    forget_preview: ForgetPreview | None = None,
) -> bytes:
    p = overview.project
    pid_url = urllib.parse.quote(p.project_id, safe="")
    run = overview.latest_run
    other_busy = (
        overview.active_slot is not None and overview.active_slot.project_id != p.project_id
    )
    slot_banner = ""
    if other_busy and overview.active_slot is not None:
        slot_banner = (
            f'<div class="card"><p>Working slot is held by '
            f"<code>{safe_text(overview.active_slot.project_id)}</code> "
            f"(run <code>{safe_text(overview.active_slot.run_id)}</code>).</p></div>"
        )
    if overview.queue_position is not None:
        slot_banner += (
            f'<div class="card"><p>Queued at position <strong>{overview.queue_position}</strong>'
            ".</p></div>"
        )
    forget_html = (
        _render_forget_card(forget_preview, csrf_token=csrf_token) if forget_preview else ""
    )

    if run is None:
        start_btns = _render_action_button(
            overview.actions["start"],
            post_url=f"/projects/{pid_url}/start",
            csrf_token=csrf_token,
        )
        if other_busy:
            start_btns += _render_action_button(
                ActionState("queue", "Join Queue", True),
                post_url=f"/projects/{pid_url}/start",
                csrf_token=csrf_token,
                extra_fields={"on_busy": ConflictChoice.QUEUE.value},
            )
            start_btns += _render_action_button(
                ActionState("pause_other", "Pause Other & Start", True),
                post_url=f"/projects/{pid_url}/start",
                csrf_token=csrf_token,
                extra_fields={"on_busy": ConflictChoice.PAUSE_OTHER.value},
            )
        body = (
            f"<h1>{safe_text(p.name)}</h1>"
            f"{slot_banner}"
            f'<div class="card"><p>Path: <code>{safe_text(p.path)}</code></p>'
            f'<div class="actions">{start_btns}</div></div>'
            f"{render_settings_card(overview, csrf_token=csrf_token)}"
            f"{forget_html}"
        )
        return _render_layout(p.name, body)

    rid_url = urllib.parse.quote(run.run_id, safe="")
    ver = str(run.version)
    pause_reason = f" ({safe_text(run.status.pause_reason)})" if run.status.pause_reason else ""
    running_badge = ' <span class="badge ok">Running</span>' if overview.is_running else ""

    buttons = [
        _render_action_button(
            overview.actions["start"],
            post_url=f"/projects/{pid_url}/start",
            csrf_token=csrf_token,
        ),
        _render_action_button(
            overview.actions["pause"],
            post_url=f"/runs/{rid_url}/pause",
            csrf_token=csrf_token,
            extra_fields={"expected_version": ver},
        ),
        _render_action_button(
            overview.actions["resume"],
            post_url=f"/runs/{rid_url}/resume",
            csrf_token=csrf_token,
            extra_fields={"expected_version": ver},
        ),
    ]
    if other_busy and overview.actions["resume"].enabled:
        buttons.append(
            _render_action_button(
                ActionState("queue_resume", "Join Queue", True),
                post_url=f"/runs/{rid_url}/resume",
                csrf_token=csrf_token,
                extra_fields={
                    "expected_version": ver,
                    "on_busy": ConflictChoice.QUEUE.value,
                },
            )
        )
        buttons.append(
            _render_action_button(
                ActionState("pause_other_resume", "Pause Other & Resume", True),
                post_url=f"/runs/{rid_url}/resume",
                csrf_token=csrf_token,
                extra_fields={
                    "expected_version": ver,
                    "on_busy": ConflictChoice.PAUSE_OTHER.value,
                },
            )
        )
    if overview.rollback_targets:
        buttons.append(
            _render_action_button(
                overview.actions["rollback"],
                post_url=f"/runs/{rid_url}/rollback",
                csrf_token=csrf_token,
                extra_fields={
                    "expected_version": ver,
                    "to_commit": overview.rollback_targets[0],
                },
            )
        )
    else:
        buttons.append(
            _render_action_button(
                overview.actions["rollback"],
                post_url=f"/runs/{rid_url}/rollback",
                csrf_token=csrf_token,
            )
        )

    task_rows = "".join(
        "<tr>"
        f"<td><code>{safe_text(tid)}</code></td>"
        f"<td>{safe_text(ts.state)}</td>"
        f"<td>{ts.attempts_used} / {ts.max_attempts}</td>"
        f"<td>{safe_text(ts.blocked_reason or '')}</td>"
        "</tr>"
        for tid, ts in run.tasks.items()
    )

    approval_cards: list[str] = []
    for ap in overview.approvals:
        aid_url = urllib.parse.quote(ap.approval_id, safe="")
        if ap.decision is None:
            decide_forms = "".join(
                '<form method="post" '
                f'action="/approvals/{aid_url}/decide">'
                f'<input type="hidden" name="csrf_token" value="{safe_text(csrf_token)}">'
                f'<input type="hidden" name="run_id" value="{safe_text(run.run_id)}">'
                f'<input type="hidden" name="expected_version" value="{ver}">'
                f'<input type="hidden" name="content_hash" value="{safe_text(ap.content_hash)}">'
                f'<input type="hidden" name="decision" value="{safe_text(dec.value)}">'
                + (
                    '<textarea name="note" rows="2" cols="50" '
                    'placeholder="What should change?"></textarea> '
                    if dec is Decision.REQUEST_CHANGES
                    else ""
                )
                + f'<button type="submit">{safe_text(label)}</button>'
                "</form>"
                for dec, label in decision_labels(ap)
            )
            dec_html = f'<div class="actions">{decide_forms}</div>'
        else:
            dec_html = f'<p>Decision: <span class="badge">{safe_text(ap.decision)}</span></p>'
        approval_cards.append(
            '<div class="card">'
            f"<h3>{safe_text(ap.title)} ({safe_text(ap.kind)})</h3>"
            f"<p>Hash: <code>{safe_text(ap.content_hash)}</code></p>"
            f"{render_approval_text(ap.rendered_text)}"
            f"{dec_html}"
            "</div>"
        )
    approvals_html = "".join(approval_cards) if approval_cards else "<p>No approvals.</p>"

    ev_items = "".join(
        f"<li>{safe_text(ev.kind)} {safe_text(json.dumps(dict(ev.payload), sort_keys=True))}</li>"
        for ev in overview.events
    )
    recovery_html = ""
    if overview.recovery is not None:
        recovery_html = (
            f"<p>Recovery: <code>{safe_text(overview.recovery.kind)}</code> — "
            f"{safe_text(overview.recovery.reason)}</p>"
        )
        if (
            overview.recovery.kind is RecoveryActionKind.PAUSE_FOR_USER_EDITS
            and overview.inspection is not None
        ):
            insp = overview.inspection
            recovery_html += (
                "<p>User changes — "
                f"edited: {safe_text(', '.join(insp.edited) or 'none')}; "
                f"added: {safe_text(', '.join(insp.added) or 'none')}; "
                f"deleted: {safe_text(', '.join(insp.deleted) or 'none')}; "
                f"unknown commits: {safe_text(insp.unknown_commits)}</p>"
                '<div class="actions">'
                + _render_action_button(
                    ActionState("keep", "Keep My Changes", True),
                    post_url=f"/runs/{rid_url}/resume",
                    csrf_token=csrf_token,
                    extra_fields={
                        "expected_version": ver,
                        "user_choice": UserResolution.KEEP.value,
                    },
                )
                + _render_action_button(
                    ActionState("set_aside", "Set Aside My Changes", True),
                    post_url=f"/runs/{rid_url}/resume",
                    csrf_token=csrf_token,
                    extra_fields={
                        "expected_version": ver,
                        "user_choice": UserResolution.SET_ASIDE.value,
                    },
                )
                + "</div>"
            )
        elif overview.recovery.kind is RecoveryActionKind.MARK_PROJECT_MISSING:
            recovery_html += (
                f'<form method="post" action="/projects/{pid_url}/relocate">'
                f'<input type="hidden" name="csrf_token" value="{safe_text(csrf_token)}">'
                f'<input type="text" name="new_path" value="{safe_text(p.path)}" required> '
                '<button type="submit">Relocate Directory</button>'
                "</form>"
            )

    stage_html = ""
    if overview.stage is not None:
        # A run that began with a brief: its steps are on the stage card; the
        # scripted-run buttons do not apply before the scaffold.
        buttons = []
        stage_html = render_stage_card(overview, csrf_token=csrf_token)
    body = (
        f"<h1>{safe_text(p.name)}{running_badge}</h1>"
        f"{slot_banner}"
        '<div class="card">'
        f"<p>Run: <code>{safe_text(run.run_id)}</code> · "
        f"Stage: <strong>{safe_text(run.status.state)}</strong>{pause_reason} · "
        f"Version: <code>{ver}</code></p>"
        f"{recovery_html}"
        f'<div class="actions">{"".join(buttons)}</div>'
        "</div>"
        f"{render_working_card(overview, csrf_token=csrf_token)}"
        f"{render_problem_card(overview)}"
        f"{render_attention_card(overview, csrf_token=csrf_token)}"
        f"{stage_html}"
        f"{render_reopen_card(overview, csrf_token=csrf_token)}"
        f"{render_usage_card(overview)}"
        f"{render_settings_card(overview, csrf_token=csrf_token)}"
        '<div class="card"><h2>Tasks</h2><table>'
        "<thead><tr><th>Task</th><th>State</th><th>Attempts</th><th>Blocked</th></tr></thead>"
        f"<tbody>{task_rows}</tbody></table></div>"
        f'<div class="card"><h2>Approvals</h2>{approvals_html}</div>'
        '<div class="card"><h2>Live Activity</h2>'
        f'<ul id="activity" data-run-id="{safe_text(run.run_id)}" '
        f'data-count="{len(overview.events)}">{ev_items}</ul>'
        "</div>"
        f"{forget_html}"
    )
    return _render_layout(p.name, body)


class DashboardServer:
    """Local `127.0.0.1` HTTP server enforcing SEC-19 and SEC-20."""

    def __init__(
        self,
        service: DashboardService,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("dashboard must bind to 127.0.0.1 only (SEC-19)")
        self._service = service
        self._start_code: str | None = secrets.token_urlsafe(32)
        self._code_lock = threading.Lock()
        self._session_id = secrets.token_urlsafe(32)
        self._csrf_token = secrets.token_urlsafe(32)
        self._stop_event = threading.Event()

        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            _linger = False

            def log_message(self, format: str, *args: object) -> None:
                del format, args

            def finish(self) -> None:
                super().finish()
                if self._linger:
                    _linger_close(self.connection)

            def _send_bytes(
                self,
                status_code: int,
                body: bytes,
                *,
                content_type: str = "text/html; charset=utf-8",
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status_code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Security-Policy", _CSP)
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                # same-origin, not no-referrer: with no-referrer, Chromium sends
                # `Origin: null` on form posts and the Origin check refuses every form.
                # Other sites still get no referrer (the start link's code stays here).
                self.send_header("Referrer-Policy", "same-origin")
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _send_error_page(self, status_code: int, message: str) -> None:
                # An error may come before the body is read; never parse it as a request.
                # Lingering close: unread request bytes would make the OS reset the
                # connection, and the client could lose this reply (seen on Windows).
                self.close_connection = True
                self._linger = True
                hint = _ERROR_HINTS.get(int(status_code), "")
                body = _render_layout(
                    f"Error {status_code}",
                    f"<h1>{status_code}</h1><p>{safe_text(message)}</p>"
                    + (f'<p class="hint">{safe_text(hint)}</p>' if hint else "")
                    + '<p><a href="/">Back to projects</a></p>',
                )
                self._send_bytes(status_code, body)

            def _send_problem_page(self, exc: Exception, doing: str) -> None:
                """An unexpected error: a reference, the log, and a report to copy."""
                where = f"{self.command} {urllib.parse.urlparse(self.path).path}"
                problem = problem_from(exc, doing)
                try:
                    log_path = str(log_problem(problem, exc, where=f"dashboard {where}"))
                except OSError as again:
                    log_path = f"(not written: {again})"
                report = problem_report(problem, where=f"dashboard {where}")
                self.close_connection = True
                self._linger = True
                body = _render_layout(
                    f"Problem {problem.problem_id}",
                    f"<h1>Problem {safe_text(problem.problem_id)}</h1>"
                    f"<p>Something went wrong while {safe_text(doing)}: "
                    f"<strong>{safe_text(problem.kind)}</strong>: {safe_text(problem.message)}</p>"
                    '<p class="hint">Your projects are safe: ARK keeps every run in its store. '
                    "Go back and try again. If it happens again, copy the report below and "
                    f"paste it to Claude. The full details are in <code>{safe_text(log_path)}"
                    "</code>.</p>"
                    f'<textarea class="report" readonly rows="12">{safe_text(report)}</textarea>'
                    '<p><a href="/">Back to projects</a></p>',
                )
                try:
                    self._send_bytes(HTTPStatus.INTERNAL_SERVER_ERROR, body)
                except OSError:
                    pass

            def _check_host(self) -> bool:
                host_hdr = self.headers.get("Host", "")
                if not secrets.compare_digest(host_hdr, parent.expected_host):
                    self._send_error_page(HTTPStatus.FORBIDDEN, "Forbidden host header")
                    return False
                return True

            def _has_valid_session(self) -> bool:
                raw_cookie = self.headers.get("Cookie", "")
                if not raw_cookie:
                    return False
                jar: http.cookies.SimpleCookie = http.cookies.SimpleCookie()
                try:
                    jar.load(raw_cookie)
                except http.cookies.CookieError:
                    return False
                morsel = jar.get("ark_session")
                if morsel is None:
                    return False
                return secrets.compare_digest(morsel.value, parent._session_id)

            def _consume_start_code(self, code: str) -> bool:
                with parent._code_lock:
                    if parent._start_code is None:
                        return False
                    if not secrets.compare_digest(code, parent._start_code):
                        return False
                    parent._start_code = None
                    return True

            def _authenticate_get(self, parsed: urllib.parse.ParseResult) -> bool:
                if not self._check_host():
                    return False
                qs = urllib.parse.parse_qs(parsed.query)
                if "code" in qs and parsed.path in ("/", "/auth"):
                    code = qs["code"][0]
                    if self._consume_start_code(code):
                        cookie = (
                            f"ark_session={parent._session_id}; HttpOnly; SameSite=Strict; Path=/"
                        )
                        self._send_bytes(
                            HTTPStatus.SEE_OTHER,
                            b"",
                            extra_headers={"Location": "/", "Set-Cookie": cookie},
                        )
                        return False
                    self._send_error_page(HTTPStatus.FORBIDDEN, "Invalid or used start code")
                    return False
                if not self._has_valid_session():
                    self._send_error_page(HTTPStatus.UNAUTHORIZED, "Authentication required")
                    return False
                return True

            def do_GET(self) -> None:
                try:
                    self._do_get()
                except Exception as exc:
                    self._send_problem_page(exc, "showing the page")

            def do_POST(self) -> None:
                try:
                    self._do_post()
                except Exception as exc:
                    self._send_problem_page(exc, "doing what you asked")

            def _do_get(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                if not self._authenticate_get(parsed):
                    return

                path = parsed.path
                if path == "/app.css":
                    self._send_bytes(
                        HTTPStatus.OK,
                        _APP_CSS.encode("utf-8"),
                        content_type="text/css; charset=utf-8",
                    )
                    return
                if path == "/app.js":
                    self._send_bytes(
                        HTTPStatus.OK,
                        _APP_JS.encode("utf-8"),
                        content_type="application/javascript; charset=utf-8",
                    )
                    return
                if path == "/":
                    self._send_bytes(HTTPStatus.OK, _render_projects_page(parent._service))
                    return
                if path == "/health":
                    self._send_bytes(HTTPStatus.OK, _render_health_page(parent._service))
                    return
                if path == "/new":
                    form = render_new_project_form(parent._csrf_token)
                    self._send_bytes(HTTPStatus.OK, _render_layout("New project", form))
                    return
                if path.startswith("/projects/"):
                    raw_pid = urllib.parse.unquote(path.removeprefix("/projects/"))
                    pid = ProjectId(raw_pid)
                    try:
                        overview = parent._service.project_overview(pid)
                        preview = parent._service.preview_forget_project(pid)
                    except KeyError:
                        self._send_error_page(HTTPStatus.NOT_FOUND, "Project not found")
                        return
                    self._send_bytes(
                        HTTPStatus.OK,
                        _render_project_page(
                            overview,
                            csrf_token=parent._csrf_token,
                            forget_preview=preview,
                        ),
                    )
                    return
                if path == "/events":
                    self._handle_sse(parsed)
                    return
                self._send_error_page(HTTPStatus.NOT_FOUND, "Not found")

            def _handle_sse(self, parsed: urllib.parse.ParseResult) -> None:
                qs = urllib.parse.parse_qs(parsed.query)
                raw_rid = qs.get("run_id", [""])[0]
                if not raw_rid:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, "run_id required")
                    return
                try:
                    since = max(0, int(qs.get("since", ["0"])[0] or "0"))
                except ValueError:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, "invalid since parameter")
                    return
                rid = RunId(raw_rid)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", _CSP)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    sent = since
                    while not parent._stop_event.is_set():
                        evts = parent._service.load_events(rid)
                        while sent < len(evts):
                            ev = evts[sent]
                            payload = json.dumps(
                                {
                                    "kind": ev.kind,
                                    "payload": json.dumps(dict(ev.payload), sort_keys=True),
                                }
                            )
                            msg = f"data: {payload}\n\n".encode()
                            self.wfile.write(msg)
                            self.wfile.flush()
                            sent += 1
                        parent._service.wait_for_update(timeout_s=0.5)
                except OSError:
                    return

            def _do_post(self) -> None:
                if not self._check_host():
                    return
                if not self._has_valid_session():
                    self._send_error_page(HTTPStatus.UNAUTHORIZED, "Authentication required")
                    return
                origin = self.headers.get("Origin", "")
                if not secrets.compare_digest(origin, parent.origin):
                    self._send_error_page(HTTPStatus.FORBIDDEN, "Invalid Origin")
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
                    return
                if urllib.parse.urlparse(self.path).path == "/projects/new":
                    self._new_project(length)
                    return
                if length < 0 or length > 65536:
                    self._send_error_page(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Invalid body size")
                    return
                raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
                form = urllib.parse.parse_qs(raw_body, keep_blank_values=True)
                csrf = form.get("csrf_token", [""])[0] or self.headers.get("X-ARK-CSRF", "")
                if not secrets.compare_digest(csrf, parent._csrf_token):
                    self._send_error_page(HTTPStatus.FORBIDDEN, "Invalid CSRF token")
                    return

                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                try:
                    if path.startswith("/projects/") and path.endswith("/start"):
                        raw_pid = urllib.parse.unquote(
                            path.removeprefix("/projects/").removesuffix("/start")
                        )
                        raw_busy = form.get("on_busy", [""])[0]
                        on_busy = ConflictChoice(raw_busy) if raw_busy else None
                        parent._service.start_run(ProjectId(raw_pid), on_busy=on_busy)
                        self._redirect_project(raw_pid)
                        return

                    if path.startswith("/projects/") and path.endswith("/settings"):
                        raw_pid = urllib.parse.unquote(
                            path.removeprefix("/projects/").removesuffix("/settings")
                        )
                        keys = ("lead", "worker", "light_worker", "workers")
                        keys += tuple(key for key, *_ in LIMIT_KEYS)
                        chosen = {key: form.get(key, [""])[0] for key in keys if key in form}
                        parent._service.set_project_settings(ProjectId(raw_pid), chosen)
                        self._redirect_project(raw_pid)
                        return

                    if path.startswith("/projects/") and path.endswith("/reopen"):
                        raw_pid = urllib.parse.unquote(
                            path.removeprefix("/projects/").removesuffix("/reopen")
                        )
                        brief = form.get("brief", [""])[0]
                        parent._service.reopen_project(ProjectId(raw_pid), brief)
                        self._redirect_project(raw_pid)
                        return

                    if path.startswith("/projects/") and path.endswith("/relocate"):
                        raw_pid = urllib.parse.unquote(
                            path.removeprefix("/projects/").removesuffix("/relocate")
                        )
                        new_path = form.get("new_path", [""])[0]
                        parent._service.relocate_project(ProjectId(raw_pid), Path(new_path))
                        self._redirect_project(raw_pid)
                        return

                    if path.startswith("/projects/") and path.endswith("/forget"):
                        raw_pid = urllib.parse.unquote(
                            path.removeprefix("/projects/").removesuffix("/forget")
                        )
                        parent._service.forget_project(ProjectId(raw_pid))
                        self._send_bytes(
                            HTTPStatus.SEE_OTHER,
                            b"",
                            extra_headers={"Location": "/"},
                        )
                        return

                    if path.startswith("/runs/") and path.endswith("/pause"):
                        raw_rid = urllib.parse.unquote(
                            path.removeprefix("/runs/").removesuffix("/pause")
                        )
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        rec = parent._service.pause_run(RunId(raw_rid), expected_version=ver)
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/runs/") and path.endswith("/resume"):
                        raw_rid = urllib.parse.unquote(
                            path.removeprefix("/runs/").removesuffix("/resume")
                        )
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        raw_choice = form.get("user_choice", [""])[0]
                        choice = UserResolution(raw_choice) if raw_choice else None
                        raw_busy = form.get("on_busy", [""])[0]
                        on_busy = ConflictChoice(raw_busy) if raw_busy else None
                        rec = parent._service.resume_run(
                            RunId(raw_rid),
                            expected_version=ver,
                            user_choice=choice,
                            on_busy=on_busy,
                        )
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/runs/") and path.endswith("/rollback"):
                        raw_rid = urllib.parse.unquote(
                            path.removeprefix("/runs/").removesuffix("/rollback")
                        )
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        to_c = CommitId(form.get("to_commit", [""])[0])
                        rec = parent._service.load_run(RunId(raw_rid))
                        parent._service.rollback_run(RunId(raw_rid), to_c, expected_version=ver)
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/runs/") and path.endswith("/advance"):
                        rid = RunId(
                            urllib.parse.unquote(
                                path.removeprefix("/runs/").removesuffix("/advance")
                            )
                        )
                        rec = parent._service.load_run(rid)
                        until = form.get("until_needed", [""])[0] == "1"
                        parent._service.advance_stage(rid, until_needed=until)
                        self._redirect_project(rec.project_id)
                        return

                    run_action = _run_action(path)
                    if run_action is not None:
                        rid, action = run_action
                        rec = parent._service.load_run(rid)

                        def field(name: str) -> str:
                            return form.get(name, [""])[0]

                        tid = TaskId(field("task_id"))
                        if action == "stop-after-step":
                            parent._service.stop_after_step(rid)
                        elif action == "unblock":
                            parent._service.unblock_task(rid, tid, field("guidance"))
                        elif action == "skip-task":
                            parent._service.skip_task(rid, tid)
                        elif action == "retry-tests":
                            parent._service.retry_tests(rid, tid, field("guidance"))
                        elif action == "dispute":
                            parent._service.resolve_dispute(
                                rid,
                                tid,
                                field("test"),
                                DisputeDecision(field("decision")),
                                field("note"),
                            )
                        else:
                            parent._service.retry_package(rid)
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/runs/") and path.endswith("/answers"):
                        rid = RunId(
                            urllib.parse.unquote(
                                path.removeprefix("/runs/").removesuffix("/answers")
                            )
                        )
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        answers = {
                            key.removeprefix("answer_"): values[0]
                            for key, values in form.items()
                            if key.startswith("answer_")
                        }
                        rec = parent._service.load_run(rid)
                        parent._service.answer_questions(rid, answers, expected_version=ver)
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/runs/") and path.endswith("/skip-research"):
                        rid = RunId(
                            urllib.parse.unquote(
                                path.removeprefix("/runs/").removesuffix("/skip-research")
                            )
                        )
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        rec = parent._service.load_run(rid)
                        parent._service.skip_research(rid, expected_version=ver)
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/runs/") and path.endswith("/resume-stage"):
                        rid = RunId(
                            urllib.parse.unquote(
                                path.removeprefix("/runs/").removesuffix("/resume-stage")
                            )
                        )
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        rec = parent._service.load_run(rid)
                        parent._service.resume_stage(rid, expected_version=ver)
                        self._redirect_project(rec.project_id)
                        return

                    if path.startswith("/approvals/") and path.endswith("/decide"):
                        raw_aid = urllib.parse.unquote(
                            path.removeprefix("/approvals/").removesuffix("/decide")
                        )
                        rid = RunId(form.get("run_id", [""])[0])
                        ver = StateVersion(int(form.get("expected_version", ["0"])[0]))
                        c_hash = form.get("content_hash", [""])[0]
                        dec = Decision(form.get("decision", [""])[0])
                        note = form.get("note", [""])[0]
                        rec = parent._service.load_run(rid)
                        parent._service.decide_approval(
                            ApprovalId(raw_aid),
                            rid,
                            c_hash,
                            dec,
                            expected_version=ver,
                            note=note,
                        )
                        self._redirect_project(rec.project_id)
                        return
                except (StaleState, StaleApproval, DomainError) as exc:
                    self._send_error_page(HTTPStatus.CONFLICT, str(exc))
                    return
                except (KeyError, ValueError) as exc:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                except RuntimeError as exc:
                    # The store's "unknown run/project" is a missing page; anything else
                    # goes on to the catch-all, which shows it as a problem.
                    if not str(exc).startswith("unknown "):
                        raise
                    self._send_error_page(HTTPStatus.NOT_FOUND, str(exc))
                    return

                self._send_error_page(HTTPStatus.NOT_FOUND, "Not found")

            def _new_project(self, length: int) -> None:
                """FR-03: the multipart new-project form, with its own size limit."""
                if length < 0 or length > MAX_NEW_PROJECT_BODY:
                    self._send_error_page(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Invalid body size")
                    return
                body = self.rfile.read(length)
                try:
                    fields = parse_multipart(self.headers.get("Content-Type", ""), body)
                except ValueError as exc:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                if not secrets.compare_digest(first_text(fields, "csrf_token"), parent._csrf_token):
                    self._send_error_page(HTTPStatus.FORBIDDEN, "Invalid CSRF token")
                    return
                brief = first_text(fields, "brief")
                brief_files = uploaded_files(fields, "brief_file")
                try:
                    if not brief.strip() and brief_files:
                        brief = brief_files[0][1].decode("utf-8-sig")
                    request = check_new_project(
                        name=first_text(fields, "name"),
                        brief=brief,
                        depth=first_text(fields, "depth") or "standard",
                        research_files=uploaded_files(fields, "research_files"),
                        check_research_files=first_text(fields, "check_research_files") == "1",
                    )
                    directory = Path(first_text(fields, "directory").strip())
                    project_id, _ = parent._service.new_project(directory, request)
                except UnicodeDecodeError:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, "the brief file is not UTF-8")
                    return
                except (IntakeError, DomainError, OSError) as exc:
                    self._send_error_page(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                self._redirect_project(project_id)

            def _redirect_project(self, project_id: str) -> None:
                loc = "/projects/" + urllib.parse.quote(project_id, safe="")
                self._send_bytes(
                    HTTPStatus.SEE_OTHER,
                    b"",
                    extra_headers={"Location": loc},
                )

        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def expected_host(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def start_url(self) -> str:
        with self._code_lock:
            code = self._start_code or ""
        return f"{self.origin}/?code={urllib.parse.quote(code, safe='')}"

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            daemon=True,
            name="ark-dashboard-http",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._service.shutdown()
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> DashboardServer:
        self.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.stop()
