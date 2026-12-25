"""Handover (B3): README, EVIDENCE.md, one status per criterion, the run's label."""

from __future__ import annotations

from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Any

import pytest
from tests.test_app_build import CLI, World, build_all, make_world, write

from ark.app.build import untar
from ark.app.final_acceptance import AcceptanceStatus, run_acceptance
from ark.app.handover import (
    BEGIN,
    END,
    EVIDENCE,
    NOT_REVIEWED,
    README,
    HandoverInfo,
    HandoverStatus,
    Label,
    Status,
    criterion_status,
    handover_label,
    run_handover,
    tool_versions,
    with_readme,
)
from ark.domain.ids import TaskId
from ark.domain.run import RunState
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event, StateChange
from ark.verify.pack import load_pack
from ark.verify.verifier import VerificationVerdict

ROOT = Path(__file__).resolve().parents[1]
INFO = HandoverInfo(
    "Python (test)",
    (("Install", "python -m pip install -e ."), ("Test", "python -m pytest -q")),
    (("pytest", "9.0.1"), ("ruff", "0.14.0")),
)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def to_handover(world: World, *, failing_acceptances: int = 0) -> None:
    build_all(world)
    world.verifier.fail_next_acceptance = failing_acceptances
    for _ in range(4):
        out = run_acceptance(world.build, world.run_id)
        if out.status is AcceptanceStatus.HANDOVER:
            break
        world.sessions.queue.append(write("src/books/cli.py", CLI))
        world.until()
    assert world.flow.state(world.run_id) is RunState.HANDOVER


def tip_files(world: World) -> dict[str, bytes]:
    repo = world.build.repair.repo
    return untar(repo.archive(repo.tip()))


def kinds(world: World) -> list[str]:
    return [e.kind for e in world.flow.store.load_events(world.run_id)]


def test_handover_writes_the_documents_checks_them_and_completes(world: World) -> None:
    to_handover(world)
    out = run_handover(world.build, world.run_id, INFO)
    assert out.status is HandoverStatus.FINISHED and out.label is Label.COMPLETE
    assert dict(out.statuses) == {"C1": Status.VERIFIED, "C2": Status.VERIFIED, "C3": Status.MANUAL}
    assert world.flow.state(world.run_id) is RunState.COMPLETED
    assert handover_label(world.flow.store.load_events(world.run_id)) == "COMPLETE"
    # The delivered project was checked in a clean sandbox, README included.
    check = world.verifier.calls[-1]
    assert str(check.task_id) == "handover"
    files = tip_files(world)
    readme = files[README].decode()
    assert readme.startswith(BEGIN) and END in readme
    assert "`python -m pytest -q`" in readme and NOT_REVIEWED in readme
    assert files["requirements-dev.txt"].decode().splitlines()[1:] == [
        "pytest==9.0.1",
        "ruff==0.14.0",
    ]
    evidence = files[EVIDENCE].decode()
    assert "**Run: COMPLETE.**" in evidence and NOT_REVIEWED in evidence
    assert "### C1: verified" in evidence and "### C3: manual" in evidence
    assert "pytest 9.0.1, ruff 0.14.0" in evidence
    documents = next(
        e for e in world.flow.store.load_events(world.run_id) if e.kind == "handover.documents"
    )
    assert f"- **Commit checked:** `{documents.payload['commit']}`" in evidence
    assert "test_c1_add_then_titles_lists_it" in evidence  # the tests run for C1
    # Each criterion has exactly one status line.
    for cid in ("C1", "C2", "C3"):
        assert sum(line.startswith(f"### {cid}:") for line in evidence.splitlines()) == 1


def test_a_failed_criterion_makes_the_run_incomplete(world: World) -> None:
    to_handover(world, failing_acceptances=3)
    out = run_handover(world.build, world.run_id, INFO)
    assert out.label is Label.INCOMPLETE and out.statuses["C1"] is Status.FAILED
    assert world.flow.state(world.run_id) is RunState.INCOMPLETE
    evidence = tip_files(world)[EVIDENCE].decode()
    assert "**Run: INCOMPLETE.**" in evidence and "Not verified: C1, C2." in evidence


def test_a_skipped_task_makes_the_run_incomplete(world: World) -> None:
    to_handover(world)
    store = world.flow.store
    record = store.load_run(world.run_id)
    store.append(
        [Event("test.skipped", {})],
        StateChange(
            run_id=world.run_id,
            tasks={TaskId("T2"): TaskStatus(TaskState.SKIPPED)},
            expected_version=record.version,
        ),
    )
    out = run_handover(world.build, world.run_id, INFO)
    assert out.label is Label.INCOMPLETE
    assert "Tasks not built: T2." in tip_files(world)[EVIDENCE].decode()


def test_a_sandbox_outage_waits_and_the_documents_are_not_written_twice(world: World) -> None:
    to_handover(world)
    real = world.build.repair.verifier
    calls: list[int] = []

    def flaky(**kwargs: Any) -> VerificationVerdict:
        calls.append(1)
        if len(calls) == 1:
            verdict = real(**kwargs)
            return dataclass_replace(verdict, infra_error="docker is not running")
        return real(**kwargs)

    world.build = dataclass_replace(
        world.build, repair=dataclass_replace(world.build.repair, verifier=flaky)
    )
    first = run_handover(world.build, world.run_id, INFO)
    assert first.status is HandoverStatus.WAITING
    assert world.flow.state(world.run_id) is RunState.HANDOVER
    tip = world.build.repair.repo.tip()
    second = run_handover(world.build, world.run_id, INFO)
    assert second.label is Label.COMPLETE
    assert kinds(world).count("handover.documents") == 1
    assert kinds(world).count("handover.checked") == 1
    # The rerun checked the same documents commit; only EVIDENCE.md was added after it.
    events = world.flow.store.load_events(world.run_id)
    checked = next(e for e in events if e.kind == "handover.checked")
    assert checked.payload["commit"] == tip


def test_handover_refuses_a_run_that_is_not_in_handover(world: World) -> None:
    build_all(world)
    with pytest.raises(Exception, match="not in Handover"):
        run_handover(world.build, world.run_id, INFO)


def test_a_readme_written_by_a_task_is_kept_and_arks_block_is_replaced() -> None:
    mine = b"# Notes\n\nWritten by the project.\n"
    once = with_readme(mine, f"{BEGIN}\nfirst\n{END}\n")
    assert once.decode().endswith("# Notes\n\nWritten by the project.\n")
    twice = with_readme(once, f"{BEGIN}\nsecond\n{END}\n")
    text = twice.decode()
    assert "second" in text and "first" not in text
    assert text.count(BEGIN) == 1 and "Written by the project." in text
    assert with_readme(twice, f"{BEGIN}\nsecond\n{END}\n") == twice  # no change, no commit


def test_every_acceptance_result_has_exactly_one_status() -> None:
    assert criterion_status("passed") is Status.VERIFIED
    assert criterion_status("failed") is Status.FAILED
    assert criterion_status("manual") is Status.MANUAL
    assert criterion_status("unverified") is Status.UNVERIFIED
    assert criterion_status("not built") is Status.UNVERIFIED
    assert criterion_status("anything else") is Status.UNVERIFIED


def test_the_python_pack_gives_the_handover_its_commands_and_tool_versions() -> None:
    pack = load_pack(ROOT / "packs" / "python")
    steps = dict(pack.handover_commands)
    assert steps["Test"] == "python -m pytest -q"
    assert pack.tools_requirements_path is not None
    names = dict(tool_versions(pack.tools_requirements_path))
    assert {"pytest", "ruff", "basedpyright"} <= set(names)


def test_the_project_page_shows_where_things_stand_and_the_handover(world: World) -> None:
    from ark.app.stages import stage_view

    to_handover(world)
    store = world.flow.store
    view = stage_view(
        store.load_run(world.run_id),
        store.load_events(world.run_id),
        store.list_approvals(world.run_id),
    )
    assert view.next_label == "Write the handover"
    run_handover(world.build, world.run_id, INFO)
    view = stage_view(
        store.load_run(world.run_id),
        store.load_events(world.run_id),
        store.list_approvals(world.run_id),
    )
    assert view.next_label is None
    assert "Tasks: T1 done, T2 done." in view.standing
    assert "Last acceptance: 1 manual, 2 passed." in view.standing
    assert view.handover_label == "COMPLETE"
    assert view.handover_statuses == {"C1": "verified", "C2": "verified", "C3": "manual"}
