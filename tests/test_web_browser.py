"""Real headless browser test for S1.7 local dashboard."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.store import SqliteStore
from ark.app import DashboardService, register_project
from ark.domain.ids import ProjectId
from ark.web import DashboardServer

_BROWSER_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
)


def _find_browser() -> Path | None:
    for cand in _BROWSER_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def test_real_browser_loads_dashboard_and_blocks_planted_script(tmp_path: Path) -> None:
    browser = _find_browser()
    if browser is None:
        pytest.skip("No local Edge/Chrome binary installed")

    store = SqliteStore.open(tmp_path / "ark.db")
    sb = FakeSandboxProvider()
    repo = FakeProjectRepo({"a.txt": b"v1"})
    svc = DashboardService(store=store, sandboxes=sb, repo_factory=lambda _p: repo)
    srv = DashboardServer(svc, host="127.0.0.1", port=0)
    try:
        pdir = tmp_path / "proj"
        pdir.mkdir()
        register_project(store, ProjectId("p1"), "Browser <script>alert(9)</script> Project", pdir)
        srv.start()
        start_url = srv.start_url

        user_data = tmp_path / "edge-profile"
        res = subprocess.run(
            [
                str(browser),
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-first-run",
                "--disable-background-networking",
                f"--user-data-dir={user_data}",
                "--virtual-time-budget=2000",
                "--dump-dom",
                start_url,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        assert "ARK-Builder" in res.stdout
        assert "Healthy" in res.stdout
        assert "Browser &lt;script&gt;alert(9)&lt;/script&gt; Project" in res.stdout
        # Second use of the same start_url in the browser is refused (403)
        res2 = subprocess.run(
            [
                str(browser),
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-first-run",
                "--disable-background-networking",
                f"--user-data-dir={tmp_path / 'edge-profile-2'}",
                "--virtual-time-budget=1000",
                "--dump-dom",
                start_url,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert res2.returncode == 0
        assert "Invalid or used start code" in res2.stdout
    finally:
        srv.stop()
        store.close()
