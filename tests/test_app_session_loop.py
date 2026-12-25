"""Tests for guarded session loop, handover, pause/restart, cancel, and paid-usage clear (S2.4)."""

from __future__ import annotations

import io
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tests.agent_recordings import init, rate, replay, result

from ark.adapters.claude_agent import ClaudeAgentRunner
from ark.adapters.fake_agent import FakeAgentRunner, Recording
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.store import SqliteStore
from ark.agent.loop import MAX_PROMPT_TOKENS, MAX_SESSION_TURNS, LoopReason
from ark.agent.tools import SessionSignals, ToolContext, build_working_tools
from ark.app.limits import resume_after_paid_usage_block, run_limited_session, usage_view
from ark.app.session_loop import (
    SessionGuard,
    SessionRunState,
    cancel_session,
    guard_tools,
    pause_session,
    resume_paused_session,
    run_guarded_session,
)
from ark.domain.ids import ProjectId, RunId, TaskId
from ark.domain.limits import LimitConfig, PaidUsageBlocked
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import (
    Event,
    Finished,
    Refused,
    Role,
    SandboxSpec,
    SessionEvent,
    SessionSpec,
    Usage,
)

T0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
PROJ = ProjectId("proj-s24")
RUN = RunId("run-s24")
TASK = TaskId("task-s24")


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _seed(store: SqliteStore) -> None:
    store.add_project(PROJ, "Demo", "C:/ark-test/demo")
    store.add_run(
        RUN,
        PROJ,
        RunStatus(RunState.BUILD),
        {TASK: TaskStatus(TaskState.IMPLEMENTING)},
        [Event("run.started", {"tip": "0" * 40})],
    )


def _spec() -> SessionSpec:
    return SessionSpec(
        model="claude-haiku-5-5",
        role=Role.WORKER,
        prompt="build",
        tools=("read_file", "write_file", "edit_file", "run", "submit"),
        max_turns=MAX_SESSION_TURNS,
        point_cap_micropoints=50_000,
    )


def _cfg() -> LimitConfig:
    return LimitConfig(
        run_limit_micropoints=200_000,
        task_limit_micropoints=100_000,
        session_cap_micropoints=50_000,
    )


def test_paid_usage_block_clears_only_after_passing_self_test(tmp_path: Path) -> None:
    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        _seed(store)
        bad_runner = FakeAgentRunner(
            [
                Recording(
                    (SessionEvent("init"),),
                    Refused(Usage(5), "Claude reported paid extra usage; ARK stops"),
                )
            ],
            healthy=False,
            health_detail="paid credential still set",
        )
        run_limited_session(store, bad_runner, RUN, TASK, _spec(), _cfg(), clock=lambda: T0)
        assert usage_view(store, RUN, _cfg()).extra_usage_refused is True

        # Failing self_test must NOT clear the paid-usage block.
        cleared_fail, report_fail = resume_after_paid_usage_block(store, bad_runner, RUN)
        assert cleared_fail is False
        assert not report_fail.ok
        assert usage_view(store, RUN, _cfg()).extra_usage_refused is True
        assert store.load_run(RUN).status.state is RunState.PAUSED
        assert store.load_run(RUN).status.pause_reason is PauseReason.USAGE_LIMIT

        # Even a stored event with self_test_ok=False must NOT clear the block.
        rec = store.load_run(RUN)
        from ark.domain.values import StateChange

        store.append(
            [Event("limit.paid_usage_cleared", {"self_test_ok": False})],
            StateChange(run_id=RUN, expected_version=rec.version),
        )
        assert usage_view(store, RUN, _cfg()).extra_usage_refused is True

        # Passing self_test clears the block and resumes the run.
        good_runner = FakeAgentRunner(
            [Recording((), Finished(Usage(2)))],
            healthy=True,
            health_detail="pro login clean",
        )
        cleared_ok, report_ok = resume_after_paid_usage_block(store, good_runner, RUN)
        assert cleared_ok is True
        assert report_ok.ok
        assert usage_view(store, RUN, _cfg()).extra_usage_refused is False
        assert store.load_run(RUN).status.state is RunState.BUILD

        # A subsequent session is now allowed (no longer PaidUsageBlocked).
        out = run_limited_session(store, good_runner, RUN, TASK, _spec(), _cfg(), clock=lambda: T0)
        assert not isinstance(getattr(out, "decision", None), PaidUsageBlocked)
    finally:
        store.close()


def test_guarded_tools_stop_runner_on_third_identical_call(tmp_path: Path) -> None:
    provider = FakeSandboxProvider()
    sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
    sb.put(_tar({"src/app.py": b"x = 1\n"}))
    runner = FakeAgentRunner([Recording((), Finished(Usage(1)))])
    guard = SessionGuard(runner=runner, sandbox=sb)
    raw_tools = build_working_tools(ToolContext(sandbox=sb, signals=SessionSignals()))
    wrapped = {t.name: t for t in guard_tools(raw_tools, guard)}

    assert wrapped["read_file"].call({"path": "src/app.py"}).ok is True
    assert guard.stop_info is None
    assert wrapped["read_file"].call({"path": "src/app.py"}).ok is True
    assert guard.stop_info is None
    res3 = wrapped["read_file"].call({"path": "src/app.py"})
    assert res3.ok is False
    assert guard.stop_info is not None
    assert guard.stop_info.reason is LoopReason.IDENTICAL_REPEAT
    assert guard.stop_info.count == 3


def test_token_cap_builds_handover_note_and_records_event(tmp_path: Path) -> None:
    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        _seed(store)
        provider = FakeSandboxProvider()
        sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
        sb.put(_tar({"src/app.py": b"x = 1\n"}))
        runner = FakeAgentRunner(
            [
                Recording(
                    (
                        SessionEvent("init"),
                        SessionEvent("text", {"text": "Finished step 1; next add CLI flag."}),
                        SessionEvent("usage", {"prompt_tokens": str(MAX_PROMPT_TOKENS)}),
                    ),
                    Finished(Usage(10, input_tokens=MAX_PROMPT_TOKENS)),
                )
            ]
        )
        outcome = run_guarded_session(
            store,
            runner,
            sb,
            RUN,
            TASK,
            _spec(),
            _cfg(),
            criteria=("C1: print hello",),
            changed_files=("src/app.py",),
            last_failure="test_cli failed",
            clock=lambda: T0,
        )
        assert outcome.state is SessionRunState.TOKEN_CAP
        assert outcome.stop_info is not None
        assert outcome.stop_info.reason is LoopReason.TOKEN_CAP
        assert outcome.handover is not None
        rendered = outcome.handover.render()
        assert "C1: print hello" in rendered
        assert "src/app.py" in rendered
        assert "test_cli failed" in rendered
        assert "Finished step 1; next add CLI flag." in rendered
        assert any(e.kind == "session.handover" for e in store.load_events(RUN))
    finally:
        store.close()


def test_pause_mid_session_survives_restart_and_resumes_cleanly(tmp_path: Path) -> None:
    db_path = tmp_path / "ark.db"
    store1 = SqliteStore.open(db_path)
    try:
        _seed(store1)
        provider = FakeSandboxProvider()
        provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
        runner = FakeAgentRunner([])
        note = pause_session(
            store1,
            runner,
            RUN,
            criteria=("C1: ok",),
            changed_files=("src/a.py",),
            last_failure="none",
            model_summary="paused mid-edit",
        )
        assert "paused mid-edit" in note.render()
        assert store1.load_run(RUN).status.state is RunState.PAUSED
        assert store1.load_run(RUN).status.pause_reason is PauseReason.USER
    finally:
        store1.close()

    # Simulated restart: fresh SqliteStore instance on the same file.
    store2 = SqliteStore.open(db_path)
    try:
        resumed_note = resume_paused_session(store2, RUN)
        assert store2.load_run(RUN).status.state is RunState.BUILD
        assert resumed_note is not None
        assert "src/a.py" in resumed_note
        assert "paused mid-edit" in resumed_note
    finally:
        store2.close()


def test_cancel_stops_cleanly_with_no_lost_work(tmp_path: Path) -> None:
    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        _seed(store)
        provider = FakeSandboxProvider()
        sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
        sb.put(_tar({"src/wip.py": b"WIP = 1\n"}))
        runner = FakeAgentRunner([])
        cancel_session(store, runner, RUN, changed_files=("src/wip.py",))
        rec = store.load_run(RUN)
        assert rec.status.state is RunState.CANCELLED
        # Workspace file is still intact — never reverted or deleted on cancel.
        assert "src/wip.py" in sb._files  # type: ignore[attr-defined]
        assert sb._files["src/wip.py"] == b"WIP = 1\n"  # type: ignore[attr-defined]
        ev = [e for e in store.load_events(RUN) if e.kind == "session.cancelled"]
        assert len(ev) == 1
        assert ev[0].payload["changed_files"] == "src/wip.py"
    finally:
        store.close()


# --- S2.4 review fixes --------------------------------------------------------


def test_run_guarded_session_wires_guard_into_offered_tools(tmp_path: Path) -> None:
    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        _seed(store)
        provider = FakeSandboxProvider()
        sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
        sb.put(_tar({"src/app.py": b"x = 1\n"}))

        class _ToolCallingRunner:
            def __init__(self, offered_tools: tuple[Any, ...]) -> None:
                self._tools = {t.name: t for t in offered_tools}
                self._stopped = False

            def self_test(self) -> Any:
                return FakeAgentRunner().self_test()

            def stop(self) -> None:
                self._stopped = True

            def run(self, spec: SessionSpec, on_event: Any) -> Any:
                del spec
                for _ in range(6):
                    if self._stopped:
                        on_event(SessionEvent("stopped"))
                        break
                    self._tools["run"].call({"argv": ["false"]})
                    on_event(SessionEvent("tool_use", {"name": "run"}))
                return Finished(Usage(3))

        outcome = run_guarded_session(
            store,
            None,
            sb,
            RUN,
            TASK,
            _spec(),
            _cfg(),
            runner_factory=_ToolCallingRunner,
            clock=lambda: T0,
        )
        assert outcome.state is SessionRunState.LOOP_STOPPED
        assert outcome.stop_info is not None
        assert outcome.stop_info.reason is LoopReason.IDENTICAL_REPEAT
        assert outcome.stop_info.count == 3
    finally:
        store.close()


def test_long_trimmed_output_still_trips_loop_detector(tmp_path: Path) -> None:
    provider = FakeSandboxProvider()
    sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
    long_log = ("\n".join(f"line {i}" for i in range(300)) + "\n").encode("utf-8")
    sb.put(_tar({"log.txt": long_log}))
    runner = FakeAgentRunner([])
    guard = SessionGuard(runner=runner, sandbox=sb)
    wrapped = {
        t.name: t
        for t in guard_tools(build_working_tools(ToolContext(sb, SessionSignals())), guard)
    }

    assert wrapped["run"].call({"argv": ["cat", "log.txt"]}).ok is True
    assert guard.stop_info is None
    assert wrapped["run"].call({"argv": ["cat", "log.txt"]}).ok is True
    assert guard.stop_info is None
    res3 = wrapped["run"].call({"argv": ["cat", "log.txt"]})
    assert res3.ok is False
    assert guard.stop_info is not None
    assert guard.stop_info.reason is LoopReason.IDENTICAL_REPEAT
    assert guard.stop_info.count == 3


def test_same_size_content_edit_changes_workspace_hash(tmp_path: Path) -> None:
    provider = FakeSandboxProvider()
    sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
    sb.put(_tar({"a.py": b"x = 1\n"}))
    runner = FakeAgentRunner([])
    guard = SessionGuard(runner=runner, sandbox=sb)
    wrapped = {
        t.name: t
        for t in guard_tools(build_working_tools(ToolContext(sb, SessionSignals())), guard)
    }

    # Same command, same file size, different content between calls -> NOT identical.
    assert wrapped["run"].call({"argv": ["true"]}).ok is True
    sb.put(_tar({"a.py": b"x = 2\n"}))
    assert wrapped["run"].call({"argv": ["true"]}).ok is True
    sb.put(_tar({"a.py": b"x = 3\n"}))
    assert wrapped["run"].call({"argv": ["true"]}).ok is True
    assert guard.stop_info is None


def test_real_adapter_emits_prompt_tokens_and_triggers_token_cap(tmp_path: Path) -> None:
    from claude_agent_sdk import AssistantMessage, TextBlock

    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        _seed(store)
        provider = FakeSandboxProvider()
        sb = provider.create(SandboxSpec("sha256:" + "0" * 64, RUN, "b"))
        msg_with_usage = AssistantMessage(
            content=[TextBlock("Summary: step 1 done.")],
            model="claude-haiku-5-5",
            usage={
                "input_tokens": 50_000,
                "cache_creation_input_tokens": 20_000,
                "cache_read_input_tokens": 15_000,
                "output_tokens": 200,
            },
        )
        runner = ClaudeAgentRunner(
            query_fn=replay([init(), rate(), msg_with_usage, result()]),
            environ={"PATH": "x"},
            work_root=tmp_path,
        )
        outcome = run_guarded_session(
            store,
            runner,
            sb,
            RUN,
            TASK,
            _spec(),
            _cfg(),
            criteria=("C1: token cap test",),
            changed_files=("src/app.py",),
            clock=lambda: T0,
        )
        assert outcome.state is SessionRunState.TOKEN_CAP
        assert outcome.stop_info is not None
        assert outcome.stop_info.reason is LoopReason.TOKEN_CAP
        assert outcome.stop_info.count == 85_000
        assert outcome.handover is not None
        assert "Summary: step 1 done." in outcome.handover.render()
    finally:
        store.close()


def test_resume_paused_session_refuses_usage_limit_pause(tmp_path: Path) -> None:
    import pytest

    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        store.add_project(PROJ, "Demo", "C:/ark-test/demo")
        store.add_run(
            RUN,
            PROJ,
            RunStatus(RunState.PAUSED, RunState.BUILD, PauseReason.USAGE_LIMIT),
            {TASK: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"tip": "0" * 40})],
        )
        with pytest.raises(ValueError, match="USAGE_LIMIT"):
            resume_paused_session(store, RUN)
        assert store.load_run(RUN).status.state is RunState.PAUSED
    finally:
        store.close()


def test_resume_after_paid_usage_block_only_lifts_usage_limit_pause(tmp_path: Path) -> None:
    store = SqliteStore.open(tmp_path / "ark.db")
    try:
        store.add_project(PROJ, "Demo", "C:/ark-test/demo")
        store.add_run(
            RUN,
            PROJ,
            RunStatus(RunState.PAUSED, RunState.BUILD, PauseReason.USER),
            {TASK: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"tip": "0" * 40})],
        )
        good_runner = FakeAgentRunner([], healthy=True, health_detail="ok")
        ok, report = resume_after_paid_usage_block(store, good_runner, RUN)
        assert ok is True
        assert report.ok is True
        # Must remain paused for USER reason!
        st = store.load_run(RUN).status
        assert st.state is RunState.PAUSED
        assert st.pause_reason is PauseReason.USER
    finally:
        store.close()
