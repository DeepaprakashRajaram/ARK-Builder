"""Single composition root constructing adapters for ARK."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ark.adapters.claude_agent import ClaudeAgentRunner, build_ark_server
from ark.adapters.docker_sandbox import SbxSandboxProvider, check_sandbox_health
from ark.adapters.git_repo import GitProjectRepo, init_git_repo
from ark.adapters.local_model import helper_from_env
from ark.adapters.package_index import NpmIndex, OsvAdvisories, PypiIndex
from ark.adapters.page_reader import HttpPageReader
from ark.adapters.skill_library import FileSkillLibrary, read_skill_folder
from ark.adapters.store import SqliteStore
from ark.app import AppContext, DashboardService
from ark.app.build_stage import BuildWiring, pack_build_wiring
from ark.app.intake import StageDeps, scope_from_packs
from ark.app.vetting import vetting_from_packs
from ark.domain.ports import ProjectRepo, SandboxProvider, Store
from ark.domain.values import HealthReport
from ark.web import DashboardServer

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKS_DIR = REPO_ROOT / "packs"
#: Default usage limit for one project's run, in points (ADR-018). Intake and
#: research use their own smaller limits inside it.
DEFAULT_RUN_LIMIT_POINTS = 500


def resolve_host_executable(
    name: str,
    *,
    path_env: str | None = None,
    pathext_env: str | None = None,
) -> Path:
    """Resolve `name` from absolute `PATH` directories only (never CWD or relative entries)."""
    raw_path = os.environ.get("PATH", "") if path_env is None else path_env
    if sys.platform == "win32":
        raw_ext = (
            os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD") if pathext_env is None else pathext_env
        )
        exts = [e for e in raw_ext.split(";") if e]
    else:
        exts = [""]
    has_ext = sys.platform == "win32" and bool(Path(name).suffix)

    for entry in raw_path.split(os.pathsep):
        if not entry:
            continue
        folder = Path(entry)
        if not folder.is_absolute():
            continue
        candidates = [folder / name] if has_ext else [folder / f"{name}{ext}" for ext in exts]
        for cand in candidates:
            if cand.is_file() and (sys.platform == "win32" or os.access(cand, os.X_OK)):
                return cand
    raise FileNotFoundError(f"{name!r} not found in absolute PATH directories")


def doctor_health() -> HealthReport:
    """Run sandbox and host health checks via the configured adapter."""
    sbx_exe = str(resolve_host_executable("sbx"))
    return check_sandbox_health(sbx_path=sbx_exe)


def sandbox_provider() -> SbxSandboxProvider:
    """Construct `SbxSandboxProvider` using the absolute-PATH `sbx` executable."""
    return SbxSandboxProvider(sbx_path=str(resolve_host_executable("sbx")))


def agent_runner(work_root: Path) -> ClaudeAgentRunner:
    """Construct the Claude Agent SDK runner; sessions run in empty folders under `work_root`.

    Call `self_test()` before the first session and after every SDK update
    (ARCHITECTURE §7.2). It starts three short sessions on the user's plan.
    """
    return ClaudeAgentRunner(work_root=work_root)


def git_repo(project_dir: Path) -> GitProjectRepo:
    """Construct a `GitProjectRepo` using the absolute-PATH `git` executable."""
    git_exe = str(resolve_host_executable("git"))
    return GitProjectRepo(project_dir, git_path=git_exe)


def create_git_repo(
    project_dir: Path, initial_files: dict[str, bytes] | None = None
) -> GitProjectRepo:
    """Initialize a fresh `GitProjectRepo` using the absolute-PATH `git` executable."""
    git_exe = str(resolve_host_executable("git"))
    return init_git_repo(project_dir, initial_files, git_path=git_exe)


def default_skill_root() -> Path:
    """`%USERPROFILE%\\.ark\\skills` (ARCHITECTURE §7.7)."""
    return Path.home() / ".ark" / "skills"


def skill_library(root: Path | None = None) -> FileSkillLibrary:
    """Construct the file-backed skill library (S4.1)."""
    return FileSkillLibrary(root if root is not None else default_skill_root())


def skill_folder_files(folder: Path) -> dict[str, bytes]:
    """Read a skill folder for review, refusing links and oversized folders."""
    return read_skill_folder(folder)


def session_runner(work_root: Path, tools: Sequence[Any]) -> ClaudeAgentRunner:
    """A runner whose sessions get exactly `tools` (ARK's own), served in process."""
    if not tools:
        return ClaudeAgentRunner(work_root=work_root)
    server = build_ark_server(tools, [t.name for t in tools])
    return ClaudeAgentRunner(work_root=work_root, mcp_servers={"ark": server})


def stage_deps(store: Store, work_root: Path) -> StageDeps:
    """Intake and research wiring: runners with ARK's tools, packs' project kinds, skills."""
    return StageDeps(
        store=store,
        runner_factory=lambda tools: session_runner(work_root, tools),
        scope=scope_from_packs(PACKS_DIR),
        run_limit_micropoints=DEFAULT_RUN_LIMIT_POINTS * 1_000_000,
        skill_library=skill_library(),
        page_reader=HttpPageReader(),
        package_index=PypiIndex(),
        vetting=vetting_from_packs(PACKS_DIR),
        package_indexes={"typescript": NpmIndex()},
        advisories=OsvAdvisories(),
        text_helper=helper_from_env(),
    )


def wheelhouse_dir() -> Path:
    """`%USERPROFILE%\\.ark\\wheelhouse`: the pack's hash-pinned tool wheels."""
    return Path.home() / ".ark" / "wheelhouse"


def build_wiring(sandboxes: SandboxProvider | None = None) -> dict[str, BuildWiring]:
    """Scaffold, Build, Acceptance and Handover wiring for each pack, by language (B4)."""

    def create_repo(project_dir: Path, files: Mapping[str, bytes]) -> ProjectRepo:
        # Reopen the repository an earlier attempt made before a crash (scaffold.py).
        if (project_dir / ".git").is_dir():
            return git_repo(project_dir)
        return create_git_repo(project_dir, dict(files))

    provider = sandboxes if sandboxes is not None else sandbox_provider()
    return {
        pack: pack_build_wiring(
            PACKS_DIR / pack,
            provider=provider,
            open_repo=git_repo,
            create_repo=create_repo,
            wheelhouse=wheelhouse_dir(),
        )
        for pack in ("python", "typescript", "go", "rust", "terraform")
        if (PACKS_DIR / pack / "pack.toml").is_file()
    }


def open_store(db_path: Path) -> SqliteStore:
    """Open the SQLite store at `db_path`."""
    return SqliteStore.open(db_path)


def open_context(
    db_path: Path,
    project_dir: Path,
    *,
    sandboxes: SandboxProvider | None = None,
) -> tuple[SqliteStore, AppContext]:
    """Construct `Store`, `SandboxProvider`, and `ProjectRepo` wired into `AppContext`."""
    store = open_store(db_path)
    try:
        sb_provider = sandboxes if sandboxes is not None else sandbox_provider()
        repo = git_repo(project_dir)
    except BaseException:
        store.close()
        raise
    return store, AppContext(
        store=store,
        sandboxes=sb_provider,
        repo=repo,
        project_dir=project_dir,
    )


def open_dashboard(
    db_path: Path,
    *,
    sandboxes: SandboxProvider | None = None,
    port: int = 0,
) -> tuple[SqliteStore, DashboardServer]:
    """Construct `Store`, `SandboxProvider`, `DashboardService`, and `DashboardServer`."""
    store = open_store(db_path)
    try:
        sb_provider = sandboxes if sandboxes is not None else sandbox_provider()
        service = DashboardService(
            store=store,
            sandboxes=sb_provider,
            repo_factory=git_repo,
            stages=stage_deps(store, db_path.parent / "sessions"),
            build=build_wiring(sb_provider),
        )
        server = DashboardServer(service, host="127.0.0.1", port=port)
    except BaseException:
        store.close()
        raise
    return store, server
