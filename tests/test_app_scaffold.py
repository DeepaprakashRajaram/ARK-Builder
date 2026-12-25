"""Scaffold (S4.5): the first commit from the approved plan and direction."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace as dataclass_replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from tests.research_fixtures import Step
from tests.test_app_direction import RULES, FakeIndex, Flow
from tests.test_app_plan import plan_submission, to_plan_gate

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.app.direction import settle_direction
from ark.app.plan import run_plan, settle_plan
from ark.app.scaffold import SCAFFOLD_TEST, run_scaffold
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.ids import RunId
from ark.domain.ports import ProjectRepo
from ark.domain.run import RunState
from ark.domain.task import TaskState
from ark.domain.vetting import PackageFacts
from ark.verify import load_pack
from ark.verify.pack import materialize_template
from ark.verify.project_packages import PackagePin, Resolution

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = materialize_template(load_pack(REPO / "packs" / "python"))


class Repos:
    def __init__(self) -> None:
        self.made: dict[Path, FakeProjectRepo] = {}
        self.checked: list[dict[str, bytes]] = []

    def create(self, path: Path, files: Mapping[str, bytes]) -> ProjectRepo:
        if path not in self.made:
            self.made[path] = FakeProjectRepo(dict(files))
        return self.made[path]

    def check(self, files: Mapping[str, bytes]) -> tuple[bool, str]:
        self.checked.append(dict(files))
        return True, "passed"


def to_scaffold(flow: Flow, plan: dict[str, object] | None = None) -> RunId:
    run_id = to_plan_gate(flow, plan)  # type: ignore[arg-type]
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    assert flow.state(run_id) is RunState.SCAFFOLD
    return run_id


@pytest.fixture
def flow(tmp_path: Path) -> Flow:
    return Flow(tmp_path)


def test_the_scaffold_commits_packages_docs_and_a_check_then_creates_the_tasks(
    flow: Flow, tmp_path: Path
) -> None:
    run_id = to_scaffold(flow)
    repos = Repos()
    out = run_scaffold(
        flow.deps,
        run_id,
        project_dir=tmp_path / "proj",
        template=TEMPLATE,
        create_repo=repos.create,
        check=repos.check,
    )
    assert out.done, out.detail
    files = repos.checked[0]
    assert "src/books/__init__.py" in files
    # books.core and books.cli are module files in the plan: no package folders for them.
    assert "src/books/core/__init__.py" not in files and "src/books/cli/__init__.py" not in files
    assert not any(p.startswith("src/app/") for p in files) and "tests/test_smoke.py" not in files
    assert {"SPEC.md", "ARCHITECTURE.md", "PLAN.md", SCAFFOLD_TEST} <= set(files)
    assert b'name = "books"' in files["pyproject.toml"]
    record = flow.store.load_run(run_id)
    assert record.status.state is RunState.BUILD
    assert [str(t) for t in record.tasks] == ["T1", "T2"]
    assert all(s.state is TaskState.PENDING for s in record.tasks.values())


def test_the_generated_scaffold_passes_lint_and_its_own_test(flow: Flow, tmp_path: Path) -> None:
    run_id = to_scaffold(flow)
    repos = Repos()
    run_scaffold(
        flow.deps,
        run_id,
        project_dir=tmp_path / "proj",
        template=TEMPLATE,
        create_repo=repos.create,
        check=repos.check,
    )
    work = tmp_path / "tree"
    for rel, data in repos.checked[0].items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_bytes(data)
    env = {**os.environ, "PYTHONPATH": str(work / "src"), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "src", "tests"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert lint.returncode == 0, lint.stdout
    test = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", SCAFFOLD_TEST],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert test.returncode == 0, test.stdout


def test_a_failed_check_commits_nothing(flow: Flow, tmp_path: Path) -> None:
    run_id = to_scaffold(flow)
    repos = Repos()
    out = run_scaffold(
        flow.deps,
        run_id,
        project_dir=tmp_path / "proj",
        template=TEMPLATE,
        create_repo=repos.create,
        check=lambda _f: (False, "lint: 3 issues"),
    )
    assert not out.done and "lint: 3 issues" in out.detail
    assert repos.made == {}
    assert flow.state(run_id) is RunState.SCAFFOLD


def to_package_scaffold(flow: Flow) -> RunId:
    run_id = flow.to_gate(
        recommendation={"option": "SQLite", "why": "queries", "would_change": "none"}
    )
    flow.decide(run_id, Decision.APPROVE)
    settle_direction(flow.deps, run_id)
    plan = plan_submission(packages=[{"name": "click", "version": ">=8.1", "purpose": "CLI"}])
    flow.steps.append(Step(submit=[plan], tool="submit_plan"))
    run_plan(flow.deps, run_id)
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    return run_id


SHA = "c" * 64


def resolved(run_id: RunId, lines: Sequence[str]) -> Resolution:
    del run_id
    assert list(lines) == ["click>=8.1"]
    return Resolution(
        (
            PackagePin("click", "8.1.8", SHA, "https://files.pythonhosted.org/c.whl", True),
            PackagePin(
                "colorama", "0.4.6", "d" * 64, "https://files.pythonhosted.org/d.whl", False
            ),
        )
    )


def test_without_a_resolver_a_plan_with_packages_stops_with_the_reason(
    flow: Flow, tmp_path: Path
) -> None:
    run_id = to_package_scaffold(flow)
    repos = Repos()
    out = run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=repos.create, check=repos.check,
    )  # fmt: skip
    assert not out.done and "without a package resolver" in out.detail
    assert repos.made == {}


def test_resolved_packages_are_locked_into_the_first_commit(flow: Flow, tmp_path: Path) -> None:
    run_id = to_package_scaffold(flow)
    repos = Repos()
    out = run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=repos.create, check=repos.check, resolve=resolved,
    )  # fmt: skip
    assert out.done, out.detail
    files = repos.checked[0]
    lock = files["requirements.lock"].decode()
    assert f"click==8.1.8 --hash=sha256:{SHA}" in lock and "colorama==0.4.6" in lock
    # pyproject declares the plan's range; the lock pins the exact hashed version.
    assert 'dependencies = ["click>=8.1"]' in files["pyproject.toml"].decode()
    assert flow.state(run_id) is RunState.BUILD


def test_a_failed_resolution_stops_the_scaffold_and_commits_nothing(
    flow: Flow, tmp_path: Path
) -> None:
    run_id = to_package_scaffold(flow)
    repos = Repos()
    out = run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=repos.create, check=repos.check,
        resolve=lambda _r, _l: Resolution((), "the resolver failed", "No matching distribution"),
    )  # fmt: skip
    assert not out.done and "could not be resolved: the resolver failed" in out.detail
    assert repos.made == {} and flow.state(run_id) is RunState.SCAFFOLD


def _flagging(flow: Flow) -> Any:
    facts = {"click": PackageFacts("click", found=True, last_release=date(2026, 11, 1))}
    return dataclass_replace(
        flow.deps, vetting={"python": RULES}, package_index=FakeIndex(facts)
    )  # colorama is unknown to this index: a flagged transitive package


def test_a_flagged_transitive_package_waits_for_the_user_then_proceeds(
    flow: Flow, tmp_path: Path
) -> None:
    run_id = to_package_scaffold(flow)
    deps = _flagging(flow)
    repos = Repos()

    def step() -> Any:
        return run_scaffold(
            deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
            create_repo=repos.create, check=repos.check, resolve=resolved,
        )  # fmt: skip

    out = step()
    assert not out.done and "waiting for your decision" in out.detail
    approval = [a for a in flow.store.list_approvals(run_id) if a.kind is ApprovalKind.PACKAGE][-1]
    assert "colorama" in approval.rendered_text
    flow.decide(run_id, Decision.APPROVE)
    assert step().done
    assert flow.state(run_id) is RunState.BUILD


def test_stopping_at_the_package_findings_cancels_the_run(flow: Flow, tmp_path: Path) -> None:
    run_id = to_package_scaffold(flow)
    deps = _flagging(flow)
    repos = Repos()
    kwargs: dict[str, Any] = {
        "project_dir": tmp_path / "proj", "template": TEMPLATE,
        "create_repo": repos.create, "check": repos.check, "resolve": resolved,
    }  # fmt: skip
    run_scaffold(deps, run_id, **kwargs)
    flow.decide(run_id, Decision.STOP)
    out = run_scaffold(deps, run_id, **kwargs)
    assert not out.done and flow.state(run_id) is RunState.CANCELLED
    assert repos.made == {}


def test_a_crash_after_the_commit_reopens_the_repository(flow: Flow, tmp_path: Path) -> None:
    run_id = to_scaffold(flow)
    repos = Repos()
    calls: list[int] = []

    def crash_once(path: Path, files: Mapping[str, bytes]) -> ProjectRepo:
        repo = repos.create(path, files)
        if not calls:
            calls.append(1)
            raise RuntimeError("the process stopped after the commit")
        return repo

    with pytest.raises(RuntimeError):
        run_scaffold(
            flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
            create_repo=crash_once, check=repos.check,
        )  # fmt: skip
    out = run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=crash_once, check=repos.check,
    )  # fmt: skip
    assert out.done
    assert len(repos.made) == 1  # the same repository, not a second one


def test_tasks_are_created_in_build_order(flow: Flow, tmp_path: Path) -> None:
    plan = plan_submission()
    plan["tasks"] = list(reversed(plan["tasks"]))  # T2 listed first, but it needs T1
    run_id = to_scaffold(flow, plan)
    repos = Repos()
    run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=repos.create, check=repos.check,
    )  # fmt: skip
    assert [str(t) for t in flow.store.load_run(run_id).tasks] == ["T1", "T2"]


def test_console_scripts_are_written_into_pyproject() -> None:
    from ark.app.scaffold import with_scripts

    files = {"pyproject.toml": TEMPLATE["pyproject.toml"]}
    out = with_scripts(files, {"kvstore": "kvstore.cli:main"})
    text = out["pyproject.toml"].decode()
    assert '[project.scripts]\nkvstore = "kvstore.cli:main"\n' in text
    assert text.index("[project.scripts]") < text.index("[tool.")
    again = with_scripts(out, {"kvstore": "kvstore.cli:run"})["pyproject.toml"].decode()
    assert again.count("[project.scripts]") == 1 and 'kvstore = "kvstore.cli:run"' in again
    import tomllib

    assert tomllib.loads(again)["project"]["scripts"] == {"kvstore": "kvstore.cli:run"}


def test_untyped_packages_are_allowed_in_basedpyright_at_scaffold(
    flow: Flow, tmp_path: Path
) -> None:
    # B11: strict checking accepts the members of packages that ship no types.
    run_id = to_package_scaffold(flow)
    repos = Repos()
    out = run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=repos.create, check=repos.check, resolve=resolved,
        untyped=lambda files: ["click"] if "requirements.lock" in files else [],
    )  # fmt: skip
    assert out.done, out.detail
    text = repos.checked[0]["pyproject.toml"].decode()
    assert 'typeCheckingMode = "strict"\nallowedUntypedLibraries = ["click"]' in text
