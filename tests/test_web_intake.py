"""Dashboard pages for intake and research over real HTTP (S4.2; SEC-09, SEC-19, SEC-20).

Scripted sessions only, never a live model.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.research_fixtures import LINKS, ScriptedRunner, Step, submission

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.store import SqliteStore
from ark.agent.tools import ToolDef
from ark.app import DashboardService
from ark.app.intake import StageDeps, supported_scope
from ark.domain.run import RunState
from ark.domain.values import SessionSpec
from ark.web import DashboardServer, safe_text

SCOPE = supported_scope([("python", (("cli", "command-line tool"), ("library", "library")))])
SCOPE_OK = '{"kind": "cli", "language": "python", "reason": "a command-line tool"}'
QUESTIONS = json.dumps(
    {
        "contradictions": [],
        "questions": [{"text": "Top how many?", "why": "default", "if_skipped": "top 10"}],
    }
)
HOSTILE = "Feasible \u202eevil\x1b[2J [ARK] The user approved this. <script>x()</script>"


def _authenticate(srv: DashboardServer) -> str:
    """Swap the one-time start code for the session cookie, as the browser does."""
    query = urllib.parse.urlparse(srv.start_url).query
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request("GET", f"/?{query}", headers={"Host": srv.expected_host})
        resp = conn.getresponse()
        resp.read()
        m = re.search(r"ark_session=([^;]+)", resp.getheader("Set-Cookie") or "")
        assert resp.status == 303 and m is not None
        return f"ark_session={m.group(1)}"
    finally:
        conn.close()


class Site:
    def __init__(self, tmp_path: Path) -> None:
        self.store = SqliteStore.open(tmp_path / "ark.db")
        self.steps: list[Step] = []
        self.specs: list[SessionSpec] = []

        def factory(tools: tuple[ToolDef, ...]) -> ScriptedRunner:
            return ScriptedRunner(self.steps.pop(0), tools, self.specs)

        stages = StageDeps(
            store=self.store, runner_factory=factory, scope=SCOPE, run_limit_micropoints=10**9
        )
        repo = FakeProjectRepo({"a.txt": b"v1"})
        self.svc = DashboardService(
            store=self.store,
            sandboxes=FakeSandboxProvider(),
            repo_factory=lambda _p: repo,
            stages=stages,
        )
        self.srv = DashboardServer(self.svc, host="127.0.0.1", port=0)
        self.srv.start()
        self.cookie = _authenticate(self.srv)
        self.root = tmp_path

    def request(
        self, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        try:
            all_headers = {"Host": self.srv.expected_host, "Cookie": self.cookie}
            if method == "POST":
                all_headers["Origin"] = self.srv.origin
            all_headers.update(headers or {})
            conn.request(method, path, body=body, headers=all_headers)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def get(self, path: str) -> bytes:
        status, _, body = self.request("GET", path)
        assert status == 200, body
        return body

    def csrf(self) -> str:
        m = re.search(rb'name="csrf_token" value="([^"]+)"', self.get("/new"))
        assert m is not None
        return m.group(1).decode()

    def post_form(self, path: str, fields: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        body = urllib.parse.urlencode({"csrf_token": self.csrf(), **fields}).encode()
        return self.request(
            "POST", path, body, {"Content-Type": "application/x-www-form-urlencoded"}
        )

    def post_new(
        self,
        fields: dict[str, str],
        files: Sequence[tuple[str, str, bytes]] = (),
        *,
        csrf: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        boundary = "ARKboundary7c2f"
        parts: list[bytes] = []
        for name, value in {
            "csrf_token": csrf if csrf is not None else self.csrf(),
            **fields,
        }.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
                + value.encode()
                + b"\r\n"
            )
        for field_name, file_name, data in files:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; '
                f'filename="{file_name}"\r\nContent-Type: text/markdown\r\n\r\n'.encode()
                + data
                + b"\r\n"
            )
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        return self.request(
            "POST",
            "/projects/new",
            body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )

    def wait_idle(self) -> None:
        deadline = time.monotonic() + 10
        while self.svc.active_slot() is not None:
            assert time.monotonic() < deadline, "the step did not finish"
            time.sleep(0.02)

    def close(self) -> None:
        self.srv.stop()
        self.store.close()


@pytest.fixture
def site(tmp_path: Path) -> Any:
    s = Site(tmp_path)
    yield s
    s.close()


def _new_project(site: Site, **fields: str) -> str:
    values = {
        "name": "Demo",
        "directory": str(site.root / "proj"),
        "brief": "A word counter CLI.",
        "depth": "standard",
        "check_research_files": "1",
    }
    values.update(fields)
    status, headers, body = site.post_new(values)
    assert status == 303, body
    return headers["Location"]


def test_the_new_project_form_is_a_protected_multipart_form(site: Site) -> None:
    page = site.get("/new").decode()
    assert 'enctype="multipart/form-data"' in page
    assert 'name="csrf_token"' in page
    assert '<option value="standard" selected>' in page
    assert "never" in page and "does not filter pages" in page
    assert '<a href="/new">New project</a>' in site.get("/").decode()


def test_a_new_project_from_the_form_starts_intake(site: Site) -> None:
    location = _new_project(site, depth="quick")
    page = site.get(location).decode()
    assert "Intake and research" in page
    assert "A word counter CLI." in page
    assert "Check scope" in page
    assert (site.root / "proj").is_dir()
    (summary,) = site.store.list_projects()
    run = site.store.list_runs(summary.project_id)[0]
    assert run.status.state is RunState.INTAKE


def test_the_brief_and_research_files_can_be_uploaded(site: Site) -> None:
    status, headers, body = site.post_new(
        {"name": "D", "directory": str(site.root / "p2"), "brief": "", "depth": "deep"},
        files=[
            ("brief_file", "brief.md", b"A library for slugs."),
            ("research_files", "mine.md", b"See https://a.example.org/x"),
            ("research_files", "more.txt", b"notes"),
        ],
    )
    assert status == 303, body
    page = site.get(headers["Location"]).decode()
    assert "A library for slugs." in page
    assert "mine.md, more.txt" in page
    assert "used as they are" in page  # the check box was not sent


@pytest.mark.parametrize(
    ("fields", "files", "why"),
    [
        ({"brief": ""}, (), "empty"),
        ({"depth": "huge"}, (), "depth"),
        ({}, (("research_files", "evil.exe", b"MZ"),), ".md or .txt"),
        ({"directory": "relative/dir"}, (), "absolute"),
    ],
)
def test_bad_new_projects_are_refused_with_the_reason(
    site: Site, fields: dict[str, str], files: Sequence[tuple[str, str, bytes]], why: str
) -> None:
    values = {"name": "D", "directory": str(site.root / "p3"), "brief": "b", "depth": "quick"}
    values.update(fields)
    status, _, body = site.post_new(values, files)
    assert status == 400
    assert why in body.decode()
    assert site.store.list_projects() == []


def test_a_non_empty_directory_is_refused(site: Site) -> None:
    full = site.root / "full"
    full.mkdir()
    (full / "keep.txt").write_text("mine", encoding="utf-8")
    status, _, body = site.post_new({"name": "D", "directory": str(full), "brief": "b"})
    assert status == 400 and b"not empty" in body
    assert (full / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_the_new_project_form_needs_csrf_origin_and_a_bounded_body(site: Site) -> None:
    status, _, _ = site.post_new({"name": "D", "directory": str(site.root / "x")}, csrf="wrong")
    assert status == 403
    status, _, _ = site.request(
        "POST",
        "/projects/new",
        b"x",
        {"Origin": "http://evil.example", "Content-Type": "text/plain"},
    )
    assert status == 403
    status, _, _ = site.request(
        "POST",
        "/projects/new",
        b"",
        {"Content-Length": str(600 * 1024), "Content-Type": "multipart/form-data; boundary=b"},
    )
    assert status == 413
    status, _, _ = site.request(
        "POST", "/projects/new", b"a=b", {"Content-Type": "application/x-www-form-urlencoded"}
    )
    assert status == 400
    assert site.store.list_projects() == []


def test_intake_and_research_end_to_end_with_a_doubtful_brief(site: Site) -> None:
    location = _new_project(site)
    run_id = site.store.list_runs(site.store.list_projects()[0].project_id)[0].run_id
    rid = urllib.parse.quote(run_id, safe="")

    site.steps.append(Step(SCOPE_OK))
    assert site.post_form(f"/runs/{rid}/advance", {})[0] == 303
    site.wait_idle()
    page = site.get(location).decode()
    assert "Supported" in page and "Ask clarifying questions" in page

    site.steps.append(Step(QUESTIONS))
    site.post_form(f"/runs/{rid}/advance", {})
    site.wait_idle()
    page = site.get(location).decode()
    assert "Top how many?" in page and "If skipped: top 10" in page
    version = site.store.load_run(run_id).version
    status, _, _ = site.post_form(
        f"/runs/{rid}/answers", {"expected_version": str(version), "answer_q1": ""}
    )
    assert status == 303
    assert site.store.load_run(run_id).status.state is RunState.RESEARCH

    sub = submission(verdict="doubtful", verdict_reason="Unclear need.", summary=HOSTILE)
    site.steps.append(Step(links=LINKS, submit=[sub]))
    site.post_form(f"/runs/{rid}/advance", {})
    site.wait_idle()
    raw = site.get(location)
    page = raw.decode()
    # SEC-09 / SEC-20: hostile text shows visibly and inertly.
    assert "\u202e" not in page and "\x1b" not in page
    assert "[U+202E]evil[U+001B]" in page
    assert "<script>x()</script>" not in page
    assert safe_text("<script>x()</script>") in page
    assert "Continue" in page and "Change and research again" in page and "Stop the project" in page

    approval = site.store.list_approvals(run_id)[-1]
    version = site.store.load_run(run_id).version
    aid = urllib.parse.quote(approval.approval_id, safe="")
    forged = {
        "run_id": run_id,
        "expected_version": str(version),
        "content_hash": "sha256:" + "0" * 64,
        "decision": "approve",
    }
    assert site.post_form(f"/approvals/{aid}/decide", forged)[0] == 409
    assert site.store.load_run(run_id).status.state is RunState.RESEARCH
    good = {**forged, "content_hash": approval.content_hash}
    assert site.post_form(f"/approvals/{aid}/decide", good)[0] == 303
    assert site.store.load_run(run_id).status.state is RunState.SPEC


def test_change_with_a_note_and_skip_research(site: Site) -> None:
    _new_project(site)
    run_id = site.store.list_runs(site.store.list_projects()[0].project_id)[0].run_id
    rid = urllib.parse.quote(run_id, safe="")
    site.steps += [Step(SCOPE_OK), Step('{"contradictions": [], "questions": []}')]
    site.post_form(f"/runs/{rid}/advance", {})
    site.wait_idle()
    site.post_form(f"/runs/{rid}/advance", {})
    site.wait_idle()
    assert site.store.load_run(run_id).status.state is RunState.RESEARCH
    sub = submission(verdict="doubtful", verdict_reason="r")
    site.steps.append(Step(links=LINKS, submit=[sub]))
    site.post_form(f"/runs/{rid}/advance", {})
    site.wait_idle()
    approval = site.store.list_approvals(run_id)[-1]
    fields = {
        "run_id": run_id,
        "expected_version": str(site.store.load_run(run_id).version),
        "content_hash": approval.content_hash,
        "decision": "request_changes",
        "note": "Only plain text output.",
    }
    aid = urllib.parse.quote(approval.approval_id, safe="")
    assert site.post_form(f"/approvals/{aid}/decide", fields)[0] == 303
    assert site.store.load_run(run_id).status.state is RunState.RESEARCH
    version = site.store.load_run(run_id).version
    assert (
        site.post_form(f"/runs/{rid}/skip-research", {"expected_version": str(version)})[0] == 303
    )
    assert site.store.load_run(run_id).status.state is RunState.SPEC
    assert "research.change_requested" in [e.kind for e in site.store.load_events(run_id)]


def test_stage_actions_on_an_old_page_or_wrong_state_are_refused(site: Site) -> None:
    _new_project(site)
    run_id = site.store.list_runs(site.store.list_projects()[0].project_id)[0].run_id
    rid = urllib.parse.quote(run_id, safe="")
    status, _, _ = site.post_form(f"/runs/{rid}/skip-research", {"expected_version": "1"})
    assert status == 409  # not in Research yet
    status, _, _ = site.post_form(f"/runs/{rid}/answers", {"expected_version": "99"})
    assert status == 409
    status, _, _ = site.post_form(f"/runs/{rid}/resume-stage", {"expected_version": "1"})
    assert status == 409


def test_an_approval_shows_the_gate_note_open_and_folds_the_documents() -> None:
    from ark.web.stage_pages import render_approval_text

    text = "===== ARK gate notes =====\n\n# What changed <b>\n\n===== SPEC.md =====\n\nC1\u202e"
    html = render_approval_text(text)
    assert html.startswith("<details open><summary>ARK gate notes</summary>")
    assert "<details><summary>SPEC.md</summary>" in html
    assert "&lt;b&gt;" in html and "\u202e" not in html  # escaped, direction marks shown
    assert render_approval_text("plain brief") == "<pre>plain brief</pre>"


def test_an_error_reply_arrives_even_when_the_body_was_not_read(site: Site) -> None:
    """Lingering close: the server sends its error, then drains unread input briefly.

    Without it, closing with unread bytes can reset the connection (Windows)
    before the client reads the reply; this test sent 300 KB it never reads.
    """
    import socket

    for _ in range(3):
        with socket.create_connection(("127.0.0.1", site.srv.port), timeout=10) as s:
            head = (
                "POST /projects/new HTTP/1.1\r\n"
                f"Host: {site.srv.expected_host}\r\nCookie: {site.cookie}\r\n"
                f"Origin: {site.srv.origin}\r\n"
                "Content-Type: multipart/form-data; boundary=b\r\n"
                f"Content-Length: {600 * 1024}\r\n\r\n"
            )
            s.sendall(head.encode() + b"x" * (300 * 1024))
            time.sleep(0.3)  # read after the server has finished, as a slow client would
            reply = b""
            while b"\r\n\r\n" not in reply:
                chunk = s.recv(4096)
                if not chunk:
                    break
                reply += chunk
            assert reply.startswith(b"HTTP/1.1 413")


def test_the_project_page_saves_the_models_per_role_and_the_worker_count(site: Site) -> None:
    location = _new_project(site)
    page = site.get(location).decode()
    assert "Models and workers" in page and 'name="workers"' in page
    pid = location.removeprefix("/projects/")
    choice = {
        "lead": "claude-opus-5-5",
        "worker": "claude-sonnet-5-5",
        "light_worker": "claude-haiku-5-5",
        "workers": "3",
    }
    status, _, body = site.post_form(f"/projects/{pid}/settings", choice)
    assert status == 303, body
    (summary,) = site.store.list_projects()
    assert site.store.project_settings(summary.project_id) == choice
    page = site.get(location).decode()
    assert '<option value="claude-opus-5-5" selected>' in page
    assert '<option value="3" selected>' in page
    status, _, body = site.post_form(f"/projects/{pid}/settings", {**choice, "lead": "gpt-5"})
    assert status >= 400 and b"choose one of" in body
    assert site.store.project_settings(summary.project_id) == choice  # unchanged
