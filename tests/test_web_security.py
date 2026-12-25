"""Security (SEC-19, SEC-20), performance (NFR-04), and FR-38 HTTP tests for `DashboardServer`."""

from __future__ import annotations

import http.client
import re
import time
import urllib.parse
from pathlib import Path

import pytest

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.store import SqliteStore
from ark.app import DashboardService, register_project
from ark.domain.approvals import ApprovalKind, content_hash
from ark.domain.ids import ApprovalId, ProjectId, RunId, TaskId
from ark.domain.run import RunState, RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event
from ark.web import DashboardServer


def _make_server(
    tmp_path: Path,
) -> tuple[SqliteStore, FakeSandboxProvider, FakeProjectRepo, DashboardService, DashboardServer]:
    store = SqliteStore.open(tmp_path / "ark.db")
    sb = FakeSandboxProvider()
    repo = FakeProjectRepo({"a.txt": b"v1"})
    svc = DashboardService(store=store, sandboxes=sb, repo_factory=lambda _p: repo)
    srv = DashboardServer(svc, host="127.0.0.1", port=0)
    srv.start()
    return store, sb, repo, svc, srv


def _authenticate(srv: DashboardServer) -> str:
    parsed = urllib.parse.urlparse(srv.start_url)
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request("GET", f"/?{parsed.query}", headers={"Host": srv.expected_host})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 303
        set_cookie = resp.getheader("Set-Cookie") or ""
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie
        m = re.search(r"ark_session=([^;]+)", set_cookie)
        assert m is not None
        return f"ark_session={m.group(1)}"
    finally:
        conn.close()


def _extract_csrf(html_bytes: bytes) -> str:
    m = re.search(rb'name="csrf_token" value="([^"]+)"', html_bytes)
    assert m is not None, "csrf_token hidden input not found"
    return m.group(1).decode("utf-8")


def test_sec19_bind_host_and_auth_and_csrf_and_host_checks(tmp_path: Path) -> None:
    store, _, _, svc, srv = _make_server(tmp_path)
    try:
        with pytest.raises(ValueError, match=r"127\.0\.0\.1 only"):
            DashboardServer(svc, host="0.0.0.0", port=0)  # noqa: S104 - testing refusal

        pid = ProjectId("p1")
        pdir = tmp_path / "proj"
        pdir.mkdir()
        register_project(store, pid, "Demo", pdir)

        start_url = srv.start_url
        parsed = urllib.parse.urlparse(start_url)

        # 1. Unauthenticated request without cookie -> 401
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/", headers={"Host": srv.expected_host})
        r1 = conn.getresponse()
        r1.read()
        assert r1.status == 401
        conn.close()

        # 2. Forged Host header -> 403
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", f"/?{parsed.query}", headers={"Host": "evil.com"})
        r2 = conn.getresponse()
        r2.read()
        assert r2.status == 403
        conn.close()

        # 3. One-time start code works once, second use -> 403
        cookie = _authenticate(srv)
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", f"/?{parsed.query}", headers={"Host": srv.expected_host})
        r3 = conn.getresponse()
        r3.read()
        assert r3.status == 403
        conn.close()

        # 4. Fetch project page with valid cookie -> 200 + csrf_token
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/projects/p1", headers={"Host": srv.expected_host, "Cookie": cookie})
        r4 = conn.getresponse()
        body4 = r4.read()
        assert r4.status == 200
        csrf = _extract_csrf(body4)
        conn.close()

        # 5. POST without Origin or with cross-origin Origin -> 403
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        form = urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8")
        conn.request(
            "POST",
            "/projects/p1/start",
            body=form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": "https://evil.com",
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(form)),
            },
        )
        r5 = conn.getresponse()
        r5.read()
        assert r5.status == 403
        conn.close()

        # 6. POST with wrong CSRF token -> 403
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        bad_form = urllib.parse.urlencode({"csrf_token": "wrong"}).encode("utf-8")
        conn.request(
            "POST",
            "/projects/p1/start",
            body=bad_form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(bad_form)),
            },
        )
        r6 = conn.getresponse()
        r6.read()
        assert r6.status == 403
        conn.close()
    finally:
        srv.stop()
        store.close()


def test_sec20_xss_csp_and_control_char_escaping(tmp_path: Path) -> None:
    store, _, repo, _, srv = _make_server(tmp_path)
    try:
        cookie = _authenticate(srv)
        pid = ProjectId("p-xss")
        pdir = tmp_path / "proj_xss"
        pdir.mkdir()
        evil_name = '<script>alert(1)</script><img src="https://evil.com/x" onerror=alert(1)>\u202e'
        register_project(store, pid, evil_name, pdir)
        rid = RunId("r-xss")
        store.add_run(
            rid,
            pid,
            RunStatus(RunState.BUILD),
            {TaskId("t1"): TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"note": "<script>evil()</script>\u202e", "tip": repo.tip()})],
        )
        h = content_hash(ApprovalKind.DIRECTION, {"spec": "<script>x</script>"})
        store.add_approval(
            ApprovalId("ap-xss"),
            rid,
            ApprovalKind.DIRECTION,
            "<svg onload=alert(1)>",
            "<script>alert('xss')</script>\u202e",
            h,
        )

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "GET", "/projects/p-xss", headers={"Host": srv.expected_host, "Cookie": cookie}
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        assert resp.status == 200
        csp = resp.getheader("Content-Security-Policy") or ""
        assert "default-src 'none'" in csp
        assert "script-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert resp.getheader("X-Frame-Options") == "DENY"
        assert resp.getheader("X-Content-Type-Options") == "nosniff"
        assert "<script>alert" not in raw
        assert "<img " not in raw
        assert "<svg " not in raw
        assert "&lt;script&gt;" in raw
        assert "[U+202E]" in raw
        conn.close()
    finally:
        srv.stop()
        store.close()


def test_50_projects_load_under_1s_and_fr38_actions_work_across_reload(tmp_path: Path) -> None:
    store, _, repo, _, srv = _make_server(tmp_path)
    try:
        cookie = _authenticate(srv)
        for i in range(50):
            pdir = tmp_path / f"p{i}"
            pdir.mkdir()
            register_project(store, ProjectId(f"p{i}"), f"Project {i}", pdir)

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        t0 = time.perf_counter()
        conn.request("GET", "/", headers={"Host": srv.expected_host, "Cookie": cookie})
        r = conn.getresponse()
        body = r.read()
        elapsed = time.perf_counter() - t0
        assert r.status == 200
        assert elapsed < 1.0, f"50 projects took {elapsed:.3f}s"
        assert b"Project 49" in body
        conn.close()

        # Start scripted run via POST, close connection ("close tab"), reload -> COMPLETED
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/projects/p0", headers={"Host": srv.expected_host, "Cookie": cookie})
        p0_html = conn.getresponse().read()
        csrf = _extract_csrf(p0_html)
        conn.close()

        form = urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST",
            "/projects/p0/start",
            body=form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(form)),
            },
        )
        r_start = conn.getresponse()
        r_start.read()
        assert r_start.status == 303
        conn.close()

        # Poll reload until background run finishes (FR-38/closing tab doesn't stop run)
        deadline = time.monotonic() + 5.0
        final_html = b""
        while time.monotonic() < deadline:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            conn.request(
                "GET", "/projects/p0", headers={"Host": srv.expected_host, "Cookie": cookie}
            )
            final_html = conn.getresponse().read()
            conn.close()
            if b"completed" in final_html:
                break
            time.sleep(0.05)
        assert b"completed" in final_html

        # Stale approval hash returns 409 Conflict
        rid = store.list_runs(ProjectId("p0"))[0].run_id
        h = content_hash(ApprovalKind.PLAN, {"plan": "step 1"})
        store.add_approval(ApprovalId("ap-1"), rid, ApprovalKind.PLAN, "Plan", "step 1", h)
        ver = str(store.load_run(rid).version)
        bad_ap = urllib.parse.urlencode(
            {
                "csrf_token": csrf,
                "run_id": rid,
                "expected_version": ver,
                "content_hash": "sha256:stale",
                "decision": "approve",
            }
        ).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST",
            "/approvals/ap-1/decide",
            body=bad_ap,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(bad_ap)),
            },
        )
        r_stale = conn.getresponse()
        r_stale.read()
        assert r_stale.status == 409
        conn.close()

        # Health endpoint returns 200
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/health", headers={"Host": srv.expected_host, "Cookie": cookie})
        r_h = conn.getresponse()
        assert r_h.status == 200
        assert b"OK" in r_h.read()
        conn.close()
        del repo
    finally:
        srv.stop()
        store.close()


def test_bug_fixes_cross_run_approval_idor_missing_dir_and_illegal_transition(
    tmp_path: Path,
) -> None:
    store, _, repo, svc, srv = _make_server(tmp_path)
    try:
        cookie = _authenticate(srv)
        p1_dir = tmp_path / "p1"
        p1_dir.mkdir()
        register_project(store, ProjectId("p1"), "P1", p1_dir)
        rid1 = RunId("r1")
        store.add_run(
            rid1,
            ProjectId("p1"),
            RunStatus(RunState.BUILD),
            {TaskId("t1"): TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": "t1", "tip": repo.tip()})],
        )
        rid2 = RunId("r2")
        store.add_run(
            rid2,
            ProjectId("p1"),
            RunStatus(RunState.BUILD),
            {TaskId("t1"): TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": "t1", "tip": repo.tip()})],
        )
        h = content_hash(ApprovalKind.DIRECTION, {"spec": "v1"})
        store.add_approval(ApprovalId("ap-r1"), rid1, ApprovalKind.DIRECTION, "Dir", "v1", h)

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/projects/p1", headers={"Host": srv.expected_host, "Cookie": cookie})
        csrf = _extract_csrf(conn.getresponse().read())
        conn.close()

        # 1. Cross-run approval IDOR: submitting ap-r1 against rid2 must fail (400/409)
        #    and leave ap-r1 undecided!
        r2_ver = str(store.load_run(rid2).version)
        idor_form = urllib.parse.urlencode(
            {
                "csrf_token": csrf,
                "run_id": rid2,
                "expected_version": r2_ver,
                "content_hash": h,
                "decision": "approve",
            }
        ).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST",
            "/approvals/ap-r1/decide",
            body=idor_form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(idor_form)),
            },
        )
        r_idor = conn.getresponse()
        r_idor.read()
        conn.close()
        assert r_idor.status in (400, 409)
        assert store.list_approvals(rid1)[0].decision is None

        # 2. Stale pause (IllegalTransition) must return 409, not 500
        svc.pause_run(rid2, expected_version=store.load_run(rid2).version)
        paused_ver = str(store.load_run(rid2).version)
        pause_form = urllib.parse.urlencode(
            {"csrf_token": csrf, "expected_version": paused_ver}
        ).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST",
            f"/runs/{rid2}/pause",
            body=pause_form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(pause_form)),
            },
        )
        r_pause = conn.getresponse()
        r_pause.read()
        conn.close()
        assert r_pause.status == 409

        # 3. Missing project directory must render MARK_PROJECT_MISSING (200), not 500
        p1_dir.rmdir()
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/projects/p1", headers={"Host": srv.expected_host, "Cookie": cookie})
        r_missing = conn.getresponse()
        body_missing = r_missing.read()
        conn.close()
        assert r_missing.status == 200
        assert b"mark_project_missing" in body_missing
    finally:
        srv.stop()
        store.close()
