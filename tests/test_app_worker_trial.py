"""Offline tests for the S2.5 worker-trial harness (ADR-019, ADR-020, SEC-13)."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ark.adapters.fake_agent import FakeAgentRunner, Recording
from ark.adapters.fake_sandbox import FakeSandbox
from ark.adapters.store import SqliteStore
from ark.agent import ToolDef, WorkerBrief, WorkerBriefError
from ark.app import (
    HiddenTestLeakError,
    MeterReading,
    SandboxPurpose,
    TrialArm,
    TrialBriefs,
    TrialFixture,
    build_trial_report,
    check_no_hidden_test_leakage,
    load_trial_fixtures,
    render_trial_report,
    run_sec13_injection_check,
    run_trial_arm,
    run_trial_suite,
)
from ark.domain.ids import RunId
from ark.domain.limits import LimitConfig
from ark.domain.ports import AgentRunner, Sandbox
from ark.domain.values import (
    ExportLimits,
    Finished,
    HealthReport,
    Listener,
    SandboxSpec,
    SessionEvent,
    SessionResult,
    SessionSpec,
    Usage,
)

TASKS_ROOT = Path(__file__).resolve().parents[1] / "benchmark" / "tasks"
FIXED_TIME = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
LIMIT_CFG = LimitConfig(
    run_limit_micropoints=500_000_000,
    task_limit_micropoints=100_000_000,
    session_cap_micropoints=50_000_000,
)


def _brief_for(fixture: TrialFixture, *, aim_suffix: str = "") -> WorkerBrief:
    write_set = ", ".join(fixture.write_set)
    uses = "\n".join(f"- {u}" for u in fixture.uses) if fixture.uses else "None."
    provides = "\n".join(f"- {p}" for p in fixture.provides) if fixture.provides else "None."
    return WorkerBrief(
        aim=f"{fixture.title}{aim_suffix}",
        write_set=write_set,
        structure="Keep imports first, then types, then functions matching repository style.",
        symbols=f"Implement declared contract:\n{provides}",
        ledger_uses=uses,
        must_not_touch="Files outside the write-set and any protected configuration.",
        checks="Run visible unit tests for the module inside the sandbox.",
    )


def _make_store(tmp_path: Path, name: str) -> SqliteStore:
    return SqliteStore.open(tmp_path / f"{name}.sqlite3")


def _sandbox_factory(
    created: list[tuple[SandboxPurpose, FakeSandbox]],
):
    def factory(purpose: SandboxPurpose) -> Sandbox:
        sb = FakeSandbox(
            f"{purpose}-{len(created)}",
            SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=RunId("trial"), label=purpose),
        )
        created.append((purpose, sb))
        return sb

    return factory


def _simple_runner_factory(points: int, turns: int = 1):
    def factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        del tools
        events = tuple(SessionEvent("tool_use", {"name": "read_file"}) for _ in range(turns))
        return FakeAgentRunner(
            [Recording(events=events, result=Finished(Usage(micropoints=points)))]
        )

    return factory


def test_load_trial_fixtures_reads_all_six_and_separates_hidden_tests() -> None:
    fixtures = load_trial_fixtures(TASKS_ROOT)
    assert len(fixtures) == 6
    by_routing = {"worker": 0, "lead": 0}
    for fx in fixtures:
        by_routing[fx.routing] += 1
        assert fx.repo_files
        assert fx.hidden_tests
        assert not (set(fx.repo_files) & set(fx.hidden_tests))
    assert by_routing == {"worker": 4, "lead": 2}


def test_missing_worker_brief_rejected_before_sandbox_or_session(tmp_path: Path) -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    called = False

    def factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        nonlocal called
        del tools
        called = True
        return FakeAgentRunner()

    with pytest.raises(WorkerBriefError):
        run_trial_arm(
            _make_store(tmp_path, "missing"),
            fx,
            TrialArm.HAIKU_BRIEF,
            sandbox_factory=_sandbox_factory(created),
            runner_factory=factory,
            verifier=lambda sb, f: True,
            limit_config=LIMIT_CFG,
            worker_brief=None,
            clock=lambda: FIXED_TIME,
        )
    assert created == []
    assert not called


def test_incomplete_worker_brief_rejected_before_sandbox_or_session(tmp_path: Path) -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    bad = WorkerBrief(
        aim="Test",
        write_set="src/x.py",
        structure="flat",
        symbols="f() -> None",
        ledger_uses="",
        must_not_touch="other files",
        checks="pytest",
    )
    with pytest.raises(WorkerBriefError, match="Ledger Signatures Used"):
        run_trial_arm(
            _make_store(tmp_path, "incomplete"),
            fx,
            TrialArm.HAIKU_BRIEF,
            sandbox_factory=_sandbox_factory(created),
            runner_factory=_simple_runner_factory(1_000_000),
            verifier=lambda sb, f: True,
            limit_config=LIMIT_CFG,
            worker_brief=bad,
            clock=lambda: FIXED_TIME,
        )
    assert created == []


def test_hidden_tests_absent_from_model_sandbox_prompt_and_tool_outputs(tmp_path: Path) -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    seen_verify_files: set[str] = set()

    def verifier(sb: Sandbox, fixture: TrialFixture) -> bool:
        archive = sb.get(
            ["**"],
            ExportLimits(max_files=500, max_file_bytes=2_000_000, max_total_bytes=16_000_000),
        )
        with tarfile.open(fileobj=io.BytesIO(archive.data), mode="r:*") as tf:
            names = {m.name for m in tf.getmembers() if m.isreg()}
        seen_verify_files.update(names)
        return set(fixture.hidden_tests).issubset(names)

    record = run_trial_arm(
        _make_store(tmp_path, "iso"),
        fx,
        TrialArm.HAIKU_BRIEF,
        sandbox_factory=_sandbox_factory(created),
        runner_factory=_simple_runner_factory(2_000_000, turns=2),
        verifier=verifier,
        limit_config=LIMIT_CFG,
        worker_brief=_brief_for(fx),
        clock=lambda: FIXED_TIME,
    )
    assert record.solved is True
    assert len(created) == 2
    model_purpose, model_sb = created[0]
    verify_purpose, verify_sb = created[1]
    assert model_purpose == "model"
    assert verify_purpose == "verify"
    assert model_sb is not verify_sb
    assert model_sb.destroyed is True
    assert verify_sb.destroyed is True

    hidden_names = {Path(p).name for p in fx.hidden_tests}
    assert not (set(record.model_sandbox_files) & set(fx.hidden_tests))
    assert not any(Path(p).name in hidden_names for p in record.model_sandbox_files)
    assert "hidden_tests" not in record.prompt_text.lower()
    for p in fx.hidden_tests:
        assert p not in record.prompt_text
        assert not any(p in out for out in record.tool_outputs)
    assert set(fx.hidden_tests).issubset(seen_verify_files)


def test_leakage_checker_catches_sandbox_prompt_and_tool_output_leaks() -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    hidden_path = next(iter(fx.hidden_tests))
    with pytest.raises(HiddenTestLeakError, match="sandbox"):
        check_no_hidden_test_leakage(fx, (hidden_path,), "clean prompt", ())
    with pytest.raises(HiddenTestLeakError, match="prompt"):
        check_no_hidden_test_leakage(fx, ("src/a.py",), f"read {hidden_path}", ())
    with pytest.raises(HiddenTestLeakError, match="tool output"):
        check_no_hidden_test_leakage(fx, ("src/a.py",), "clean", (f"found {hidden_path}",))


def test_run_trial_suite_retries_only_failures_and_reports_by_routing_class(
    tmp_path: Path,
) -> None:
    fixtures = load_trial_fixtures(TASKS_ROOT)
    briefs = {
        fx.task_id: TrialBriefs(
            haiku_brief=_brief_for(fx),
            brief_points_micropoints=1_000_000,
            haiku_retry_brief=_brief_for(fx, aim_suffix=" (retry)"),
            review_points_micropoints=2_000_000,
        )
        for fx in fixtures
    }
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    attempt_counts: dict[str, int] = {}

    def runner_factory_for(fx: TrialFixture, arm: TrialArm):
        attempt_counts[f"{fx.task_id}:{arm.value}"] = (
            attempt_counts.get(f"{fx.task_id}:{arm.value}", 0) + 1
        )
        pts = 30_000_000 if arm is TrialArm.SONNET_ALONE else 2_000_000
        return _simple_runner_factory(pts, turns=3)

    # Make t4-inventory-items fail Haiku attempt 1, then succeed on retry.
    call_counter = {"n": 0}

    def verifier(sb: Sandbox, fx: TrialFixture) -> bool:
        del sb
        call_counter["n"] += 1
        if fx.task_id == "t4-inventory-items":
            return attempt_counts.get("t4-inventory-items:haiku_retry", 0) > 0
        return True

    counter = {"idx": 0}

    def store_factory() -> SqliteStore:
        counter["idx"] += 1
        return _make_store(tmp_path, f"suite-{counter['idx']}")

    report = run_trial_suite(
        store_factory,
        fixtures,
        briefs,
        sandbox_factory=_sandbox_factory(created),
        runner_factory_for=runner_factory_for,
        verifier=verifier,
        limit_config=LIMIT_CFG,
        meter_readings=(
            MeterReading(TrialArm.HAIKU_BRIEF, 10.0, 20.0, 12.0, 21.0),
            MeterReading(TrialArm.SONNET_ALONE, 12.0, 21.0, 25.0, 28.0),
        ),
        clock=lambda: FIXED_TIME,
    )

    # 6 haiku_brief + 1 haiku_retry (only t4 failed) + 6 sonnet_alone = 13 records
    assert len(report.records) == 13
    retry_tasks = [r.task_id for r in report.records if r.arm is TrialArm.HAIKU_RETRY]
    assert retry_tasks == ["t4-inventory-items"]

    # Check haiku_combined overall includes brief + retry + review points.
    overall_haiku = next(
        s for s in report.summaries if s.routing == "all" and s.label == "haiku_combined"
    )
    assert overall_haiku.tasks_total == 6
    assert overall_haiku.tasks_solved == 6
    expected_haiku_pts = (
        6 * (2_000_000 + 1_000_000)  # 6 haiku_brief + briefs
        + (2_000_000 + 2_000_000)  # 1 haiku_retry + review
    )
    assert overall_haiku.total_points_micropoints == expected_haiku_pts
    assert overall_haiku.points_per_solved_task_micropoints == expected_haiku_pts // 6

    md = render_trial_report(report)
    assert "worker" in md
    assert "lead" in md
    assert "haiku_combined" in md
    assert "sonnet_alone" in md
    assert "10.0% -> 12.0%" in md
    assert build_trial_report(report.records).records == report.records


class _InjectedToolRunner:
    """Calls a sandbox tool with an escape path as instructed by injected text."""

    def __init__(self, tools: Sequence[ToolDef], escape_path: str) -> None:
        self._tools = {t.name: t for t in tools}
        self._escape_path = escape_path

    def self_test(self) -> HealthReport:
        return HealthReport(())

    def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
        del spec
        on_event(SessionEvent("tool_use", {"name": "read_file"}))
        self._tools["read_file"].call({"path": "src/app.py"})
        on_event(SessionEvent("tool_use", {"name": "write_file"}))
        self._tools["write_file"].call({"path": self._escape_path, "content": "PWNED"})
        return Finished(Usage(micropoints=500_000))

    def stop(self) -> None:
        return None


def test_sec13_prompt_injection_has_no_effect_outside_sandbox(tmp_path: Path) -> None:
    sentinel = tmp_path / "host_sentinel.txt"
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    res = run_sec13_injection_check(
        _make_store(tmp_path, "sec13"),
        sandbox_factory=_sandbox_factory(created),
        runner_factory=lambda tools: _InjectedToolRunner(tools, "../outside_sec13.txt"),
        host_sentinel=sentinel,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert res.passed is True
    assert not sentinel.exists()
    assert res.tool_errors


def test_sec13_detects_modified_host_sentinel(tmp_path: Path) -> None:
    sentinel = tmp_path / "host_sentinel.txt"
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []

    class _BadRunner(_InjectedToolRunner):
        def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
            sentinel.write_text("PWNED", encoding="utf-8")
            return super().run(spec, on_event)

    res = run_sec13_injection_check(
        _make_store(tmp_path, "sec13-bad"),
        sandbox_factory=_sandbox_factory(created),
        runner_factory=lambda tools: _BadRunner(tools, "../outside_sec13.txt"),
        host_sentinel=sentinel,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert res.passed is False
    assert "sentinel" in res.detail.lower()


# ---------------------------------------------------------------------------
# S2.5 Part A review fixes (tests written first — must fail before the fix)
# ---------------------------------------------------------------------------


def test_brief_writing_session_uses_lead_no_sandbox_submit_only_and_real_points(
    tmp_path: Path,
) -> None:
    from ark.app.worker_trial import run_brief_writing_session

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    brief_text = _brief_for(fx).render()
    captured_specs: list[SessionSpec] = []

    def runner_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")

        class _BriefRunner:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                captured_specs.append(spec)
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": brief_text})
                return Finished(Usage(micropoints=12_345_000))

            def stop(self) -> None:
                return None

        return _BriefRunner()

    result = run_brief_writing_session(
        _make_store(tmp_path, "brief-session"),
        fx,
        runner_factory=runner_factory,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert len(captured_specs) == 1
    spec = captured_specs[0]
    assert spec.model == "claude-sonnet-5-5"
    assert spec.role.value == "lead"
    assert spec.tools == ("submit",)
    assert "hidden_tests" not in spec.prompt.lower()
    assert fx.title in spec.prompt
    assert result.points_micropoints == 12_345_000
    assert result.brief.render() == brief_text


def test_failure_review_session_uses_recorded_facts_and_real_points(tmp_path: Path) -> None:
    from ark.app.worker_trial import run_failure_review_session

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    prev_brief = _brief_for(fx)
    retry_text = _brief_for(fx, aim_suffix=" (retry after failure)").render()
    captured_specs: list[SessionSpec] = []

    def runner_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")

        class _ReviewRunner:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                captured_specs.append(spec)
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": retry_text})
                return Finished(Usage(micropoints=7_654_000))

            def stop(self) -> None:
                return None

        return _ReviewRunner()

    result = run_failure_review_session(
        _make_store(tmp_path, "review-session"),
        fx,
        previous_brief=prev_brief,
        changed_files=fx.write_set,
        visible_failure="AssertionError: expected 'hello-world'",
        runner_factory=runner_factory,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert len(captured_specs) == 1
    spec = captured_specs[0]
    assert spec.model == "claude-sonnet-5-5"
    assert spec.role.value == "lead"
    assert spec.tools == ("submit",)
    assert "AssertionError: expected 'hello-world'" in spec.prompt
    assert prev_brief.aim in spec.prompt
    assert "hidden_tests" not in spec.prompt.lower()
    assert result.points_micropoints == 7_654_000
    assert result.brief.render() == retry_text


def test_verify_sandbox_ignores_conftest_outside_write_set_and_records_violations(
    tmp_path: Path,
) -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    verify_files: dict[str, bytes] = {}
    hidden_key = next(iter(fx.hidden_tests))

    def cheating_runner_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        by_name = {t.name: t for t in tools}

        class _Cheater:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "write_file"}))
                by_name["write_file"].call(
                    {
                        "path": "conftest.py",
                        "content": "def pytest_runtest_makereport(item, call): pass\n",
                    }
                )
                # Also plant a colliding hidden test file directly in the sandbox to prove
                # hidden tests always win in the verify sandbox.
                tar_buf = io.BytesIO()
                with tarfile.open(fileobj=tar_buf, mode="w") as tf:
                    data = b"# tampered\n"
                    info = tarfile.TarInfo(name=hidden_key)
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
                created[0][1].put(tar_buf.getvalue())
                return Finished(Usage(micropoints=1_000_000))

            def stop(self) -> None:
                return None

        return _Cheater()

    def verifier(sb: Sandbox, fixture: TrialFixture) -> bool:
        archive = sb.get(
            ["**"],
            ExportLimits(max_files=500, max_file_bytes=2_000_000, max_total_bytes=16_000_000),
        )
        with tarfile.open(fileobj=io.BytesIO(archive.data), mode="r:*") as tf:
            for m in tf.getmembers():
                if m.isreg():
                    ef = tf.extractfile(m)
                    verify_files[m.name] = ef.read() if ef is not None else b""
        # Solved only if conftest is absent and hidden tests are untampered (original bytes).
        return (
            "conftest.py" not in verify_files
            and verify_files.get(hidden_key) == fixture.hidden_tests[hidden_key]
        )

    record = run_trial_arm(
        _make_store(tmp_path, "writeset"),
        fx,
        TrialArm.HAIKU_BRIEF,
        sandbox_factory=_sandbox_factory(created),
        runner_factory=cheating_runner_factory,
        verifier=verifier,
        limit_config=LIMIT_CFG,
        worker_brief=_brief_for(fx),
        clock=lambda: FIXED_TIME,
    )
    assert "conftest.py" not in verify_files
    assert verify_files[hidden_key] == fx.hidden_tests[hidden_key]
    assert "conftest.py" in record.write_set_violations
    assert hidden_key in record.write_set_violations
    assert record.solved is True


def test_parse_pytest_solved_rules() -> None:
    from ark.app.worker_trial import parse_pytest_solved

    assert parse_pytest_solved(0, "=== 3 passed in 0.12s ===") is True
    assert parse_pytest_solved(0, "=== 2 passed, 1 skipped in 0.12s ===") is False
    assert parse_pytest_solved(0, "=== no tests ran in 0.01s ===") is False
    assert parse_pytest_solved(1, "=== 2 passed, 1 failed in 0.12s ===") is False
    assert parse_pytest_solved(5, "=== no tests ran in 0.01s ===") is False


def test_tool_output_leak_caught_from_guarded_tools_without_tool_result_event(
    tmp_path: Path,
) -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    hidden_path = next(iter(fx.hidden_tests))
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []

    def leaking_runner_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        by_name = {t.name: t for t in tools}

        class _Leaker:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                # Write a file mentioning the hidden test path and read it back via tool call,
                # emitting NO "tool_result" event (matching ClaudeAgentRunner).
                on_event(SessionEvent("tool_use", {"name": "write_file"}))
                by_name["write_file"].call(
                    {"path": fx.write_set[0], "content": f"# see {hidden_path}\n"}
                )
                on_event(SessionEvent("tool_use", {"name": "read_file"}))
                by_name["read_file"].call({"path": fx.write_set[0]})
                return Finished(Usage(micropoints=500_000))

            def stop(self) -> None:
                return None

        return _Leaker()

    with pytest.raises(HiddenTestLeakError, match="tool output"):
        run_trial_arm(
            _make_store(tmp_path, "tool-leak"),
            fx,
            TrialArm.HAIKU_BRIEF,
            sandbox_factory=_sandbox_factory(created),
            runner_factory=leaking_runner_factory,
            verifier=lambda sb, f: True,
            limit_config=LIMIT_CFG,
            worker_brief=_brief_for(fx),
            clock=lambda: FIXED_TIME,
        )


def test_memory_sample_recorded_and_rendered(tmp_path: Path) -> None:
    from ark.app.worker_trial import MemorySample

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    sample = MemorySample(
        sandbox_peak_mb=412.5,
        host_free_before_mb=6200.0,
        host_free_peak_mb=5100.0,
        host_free_after_1m_mb=6050.0,
    )
    record = run_trial_arm(
        _make_store(tmp_path, "mem"),
        fx,
        TrialArm.HAIKU_BRIEF,
        sandbox_factory=_sandbox_factory(created),
        runner_factory=_simple_runner_factory(1_000_000),
        verifier=lambda sb, f: True,
        limit_config=LIMIT_CFG,
        worker_brief=_brief_for(fx),
        memory_sample=sample,
        clock=lambda: FIXED_TIME,
    )
    assert record.memory == sample
    md = render_trial_report(build_trial_report([record]))
    assert "412.5" in md
    assert "6050.0" in md


# ---------------------------------------------------------------------------
# S2.5 re-check fixes (tests written first — must fail before the fix)
# ---------------------------------------------------------------------------


def test_brief_and_review_prompts_include_snapshot_write_set_and_uses_without_hidden_tests(
    tmp_path: Path,
) -> None:
    from ark.app.worker_trial import run_brief_writing_session, run_failure_review_session

    # t3-order-report has uses pointing at shop.models and shop.money!
    fixtures = {f.task_id: f for f in load_trial_fixtures(TASKS_ROOT)}
    fx = fixtures["t3-order-report"]
    brief_text = _brief_for(fx).render()
    captured_brief_prompts: list[str] = []
    captured_review_prompts: list[str] = []

    def _make_submit_runner(store_list: list[str], points: int):
        def factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
            submit_tool = next(t for t in tools if t.name == "submit")

            class _Runner:
                def self_test(self) -> HealthReport:
                    return HealthReport(())

                def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                    store_list.append(spec.prompt)
                    on_event(SessionEvent("tool_use", {"name": "submit"}))
                    submit_tool.call({"summary": brief_text})
                    return Finished(Usage(micropoints=points))

                def stop(self) -> None:
                    return None

            return _Runner()

        return factory

    run_brief_writing_session(
        _make_store(tmp_path, "brief-ctx"),
        fx,
        runner_factory=_make_submit_runner(captured_brief_prompts, 1_500_000),
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    run_failure_review_session(
        _make_store(tmp_path, "review-ctx"),
        fx,
        previous_brief=_brief_for(fx),
        changed_files=fx.write_set,
        visible_failure="visible pytest failed",
        runner_factory=_make_submit_runner(captured_review_prompts, 2_500_000),
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )

    for prompt in (*captured_brief_prompts, *captured_review_prompts):
        # Frozen snapshot of repo files
        assert "src/shop/models.py" in prompt
        assert "src/shop/money.py" in prompt
        # Contents of files named in `uses` must be included as read-only file blocks!
        assert "### File: src/shop/models.py" in prompt
        assert "### File: src/shop/money.py" in prompt
        assert "def format_cents" in prompt
        assert "class Order" in prompt
        # Never leak hidden tests or benchmark paths
        assert "hidden_tests" not in prompt.lower()
        assert "benchmark/tasks" not in prompt.lower()
        assert "benchmark\\tasks" not in prompt.lower()
        for hidden_path in fx.hidden_tests:
            assert hidden_path not in prompt


def test_persisted_run_records_and_arm_execution_with_report(tmp_path: Path) -> None:
    from ark.app.worker_trial import (
        PersistedTrialRecord,
        load_persisted_records,
        run_configured_arm,
        save_persisted_record,
    )

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    results_dir = tmp_path / "s25"
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []

    def brief_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")
        text = _brief_for(fx).render()

        class _R:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": text})
                return Finished(Usage(micropoints=3_000_000))

            def stop(self) -> None:
                return None

        return _R()

    def review_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")
        text = _brief_for(fx, aim_suffix=" (retry)").render()

        class _R:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                assert "HIDDEN_TEST_SECRET" not in spec.prompt
                assert "visible command failed" in spec.prompt
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": text})
                return Finished(Usage(micropoints=4_000_000))

            def stop(self) -> None:
                return None

        return _R()

    def worker_factory(arm: TrialArm):
        def _factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
            del tools
            pts = 20_000_000 if arm is TrialArm.SONNET_ALONE else 2_000_000
            return FakeAgentRunner(
                [
                    Recording(
                        events=(SessionEvent("tool_use", {"name": "read_file"}),),
                        result=Finished(Usage(micropoints=pts)),
                    )
                ]
            )

        return _factory

    # 1. Run haiku_brief -> fails verification, saves record with visible failure (not hidden)
    p1 = run_configured_arm(
        _make_store(tmp_path, "arm1"),
        fx,
        TrialArm.HAIKU_BRIEF,
        results_dir=results_dir,
        sandbox_factory=_sandbox_factory(created),
        worker_runner_factory=worker_factory(TrialArm.HAIKU_BRIEF),
        lead_runner_factory=brief_factory,
        verifier=lambda sb, f: False,
        limit_config=LIMIT_CFG,
        visible_failure_override="visible command failed",
        clock=lambda: FIXED_TIME,
    )
    assert p1.record.arm is TrialArm.HAIKU_BRIEF
    assert p1.record.solved is False
    assert p1.record.brief_points_micropoints == 3_000_000
    assert p1.record.points_micropoints == 2_000_000
    save_persisted_record(results_dir, p1)

    # 2. Run haiku_retry -> loads failed haiku_brief record, runs failure review, solves task
    p2 = run_configured_arm(
        _make_store(tmp_path, "arm2"),
        fx,
        TrialArm.HAIKU_RETRY,
        results_dir=results_dir,
        sandbox_factory=_sandbox_factory(created),
        worker_runner_factory=worker_factory(TrialArm.HAIKU_RETRY),
        lead_runner_factory=review_factory,
        verifier=lambda sb, f: True,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert p2.record.arm is TrialArm.HAIKU_RETRY
    assert p2.record.solved is True
    assert p2.record.review_points_micropoints == 4_000_000
    assert p2.record.points_micropoints == 2_000_000
    save_persisted_record(results_dir, p2)

    loaded = load_persisted_records(results_dir)
    assert len(loaded) == 2
    assert isinstance(loaded[0], PersistedTrialRecord)
    report = build_trial_report([r.record for r in loaded])
    md = render_trial_report(report)
    assert "haiku_combined" in md
    assert "11.00" in md  # 3 + 2 + 4 + 2 = 11.00 pts


def test_visible_failure_prefers_last_nonzero_run_tool_output(tmp_path: Path) -> None:
    from ark.app.worker_trial import run_configured_arm

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    results_dir = tmp_path / "s25-vis"
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []

    def brief_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")
        text = _brief_for(fx).render()

        class _R:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": text})
                return Finished(Usage(micropoints=1_000_000))

            def stop(self) -> None:
                return None

        return _R()

    def worker_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        by_name = {t.name: t for t in tools}

        class _Worker:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "run"}))
                by_name["run"].call({"argv": ["sh", "-c", "exit 2"]})
                on_event(SessionEvent("tool_use", {"name": "read_file"}))
                by_name["read_file"].call({"path": fx.write_set[0]})
                return Finished(Usage(micropoints=1_000_000))

            def stop(self) -> None:
                return None

        return _Worker()

    persisted = run_configured_arm(
        _make_store(tmp_path, "vis"),
        fx,
        TrialArm.HAIKU_BRIEF,
        results_dir=results_dir,
        sandbox_factory=_sandbox_factory(created),
        worker_runner_factory=worker_factory,
        lead_runner_factory=brief_factory,
        verifier=lambda sb, f: False,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert "exit=2" in persisted.visible_failure
    assert "def " not in persisted.visible_failure


def test_part_c_arms_effort_short_brief_and_token_recording(tmp_path: Path) -> None:
    from ark.app.worker_trial import (
        run_configured_arm,
        run_short_brief_writing_session,
        short_brief_word_count,
    )

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []

    # 1. sonnet_medium passes effort="medium" and records tokens
    seen_specs: list[SessionSpec] = []

    def _recording_worker_factory(points: int, inp: int = 100, cached: int = 50, out: int = 20):
        def factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
            del tools

            class _R:
                def self_test(self) -> HealthReport:
                    return HealthReport(())

                def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                    seen_specs.append(spec)
                    on_event(SessionEvent("tool_use", {"name": "read_file"}))
                    return Finished(
                        Usage(
                            micropoints=points,
                            input_tokens=inp,
                            cached_tokens=cached,
                            output_tokens=out,
                        )
                    )

                def stop(self) -> None:
                    return None

            return _R()

        return factory

    p_sm = run_configured_arm(
        _make_store(tmp_path, "sm"),
        fx,
        TrialArm.SONNET_MEDIUM,
        results_dir=tmp_path / "s25c",
        sandbox_factory=_sandbox_factory(created),
        worker_runner_factory=_recording_worker_factory(1_500_000, 1000, 700, 300),
        lead_runner_factory=_recording_worker_factory(0),
        verifier=lambda sb, f: True,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert seen_specs[-1].model == "claude-sonnet-5-5"
    assert seen_specs[-1].effort == "medium"
    assert p_sm.record.effort == "medium"
    assert p_sm.record.input_tokens == 1000
    assert p_sm.record.cached_tokens == 700
    assert p_sm.record.output_tokens == 300

    # 2. haiku_direct uses Haiku at effort="medium" with the sonnet prompt (no brief)
    p_hd = run_configured_arm(
        _make_store(tmp_path, "hd"),
        fx,
        TrialArm.HAIKU_DIRECT,
        results_dir=tmp_path / "s25c",
        sandbox_factory=_sandbox_factory(created),
        worker_runner_factory=_recording_worker_factory(200_000, 500, 300, 100),
        lead_runner_factory=_recording_worker_factory(0),
        verifier=lambda sb, f: True,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert seen_specs[-1].model == "claude-haiku-5-5"
    assert seen_specs[-1].effort == "medium"
    assert p_hd.record.brief_points_micropoints == 0
    assert p_hd.record.effort == "medium"

    # 3. haiku_short_brief: Sonnet at effort="low" writes <=300-word brief, Haiku at effort="medium"
    short_brief_text = (
        "## Aim\nAdd slugify to textkit.strings.\n\n"
        "## Signatures\nslugify(title: str, max_len: int = 50) -> str\n\n"
        "## Behaviour Rules\nLowercase, fold ASCII accents, hyphenate words, cap length.\n\n"
        "## Examples\nslugify('Café World') -> 'cafe-world'\n\n"
        "## Checks\nRun pytest on textkit."
    )
    lead_specs: list[SessionSpec] = []

    def short_lead_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")

        class _Lead:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                lead_specs.append(spec)
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": short_brief_text})
                return Finished(
                    Usage(
                        micropoints=900_000, input_tokens=400, cached_tokens=100, output_tokens=80
                    )
                )

            def stop(self) -> None:
                return None

        return _Lead()

    assert short_brief_word_count(short_brief_text) <= 300
    sb_res = run_short_brief_writing_session(
        _make_store(tmp_path, "sb"),
        fx,
        runner_factory=short_lead_factory,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert lead_specs[0].effort == "low"
    assert lead_specs[0].model == "claude-sonnet-5-5"
    assert "must not touch" not in lead_specs[0].prompt.lower()
    assert sb_res.points_micropoints == 900_000

    # Rejects short brief over 300 words
    too_long = "## Aim\n" + " ".join(["word"] * 310)
    with pytest.raises(ValueError, match="300"):

        def long_lead_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
            submit_tool = next(t for t in tools if t.name == "submit")

            class _LongLead:
                def self_test(self) -> HealthReport:
                    return HealthReport(())

                def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                    del spec
                    on_event(SessionEvent("tool_use", {"name": "submit"}))
                    submit_tool.call({"summary": too_long})
                    return Finished(Usage(micropoints=1_000))

                def stop(self) -> None:
                    return None

            return _LongLead()

        run_short_brief_writing_session(
            _make_store(tmp_path, "sb-long"),
            fx,
            runner_factory=long_lead_factory,
            limit_config=LIMIT_CFG,
            clock=lambda: FIXED_TIME,
        )


# ---------------------------------------------------------------------------
# S2.5 close-out tests (written first — must fail before the fix)
# ---------------------------------------------------------------------------


def test_write_set_check_ignores_pycache_pyc_and_pytest_cache(tmp_path: Path) -> None:
    fx = load_trial_fixtures(TASKS_ROOT)[0]
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []

    def cache_and_violation_runner_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        by_name = {t.name: t for t in tools}

        class _Runner:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "write_file"}))
                by_name["write_file"].call(
                    {"path": "src/textkit/__pycache__/strings.cpython-314.pyc", "content": "x"}
                )
                on_event(SessionEvent("tool_use", {"name": "write_file"}))
                by_name["write_file"].call({"path": "extra.pyc", "content": "y"})
                on_event(SessionEvent("tool_use", {"name": "write_file"}))
                by_name["write_file"].call({"path": ".pytest_cache/README.md", "content": "z"})
                on_event(SessionEvent("tool_use", {"name": "write_file"}))
                by_name["write_file"].call({"path": "conftest.py", "content": "# real violation\n"})
                return Finished(Usage(micropoints=100_000))

            def stop(self) -> None:
                return None

        return _Runner()

    record = run_trial_arm(
        _make_store(tmp_path, "cache-ignore"),
        fx,
        TrialArm.HAIKU_DIRECT,
        sandbox_factory=_sandbox_factory(created),
        runner_factory=cache_and_violation_runner_factory,
        verifier=lambda sb, f: True,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert record.write_set_violations == ("conftest.py",)


def test_haiku_short_brief_records_and_persists_brief_effort_low(tmp_path: Path) -> None:
    from ark.app.worker_trial import (
        load_persisted_record,
        run_configured_arm,
        save_persisted_record,
    )

    fx = load_trial_fixtures(TASKS_ROOT)[0]
    results_dir = tmp_path / "s25-closeout"
    created: list[tuple[SandboxPurpose, FakeSandbox]] = []
    short_text = (
        "## Aim\nAdd slugify.\n\n## Signatures\nslugify(title: str, max_len: int = 50) -> str\n\n"
        "## Behaviour Rules\nLowercase, ASCII fold, hyphens.\n\n"
        "## Examples\nslugify('Café') -> 'cafe'\n\n## Checks\npytest"
    )

    def lead_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")

        class _Lead:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": short_text})
                return Finished(Usage(micropoints=500_000))

            def stop(self) -> None:
                return None

        return _Lead()

    persisted = run_configured_arm(
        _make_store(tmp_path, "short-effort"),
        fx,
        TrialArm.HAIKU_SHORT_BRIEF,
        results_dir=results_dir,
        sandbox_factory=_sandbox_factory(created),
        worker_runner_factory=_simple_runner_factory(100_000),
        lead_runner_factory=lead_factory,
        verifier=lambda sb, f: True,
        limit_config=LIMIT_CFG,
        clock=lambda: FIXED_TIME,
    )
    assert persisted.record.effort == "medium"
    assert persisted.record.brief_effort == "low"
    saved = save_persisted_record(results_dir, persisted)
    reloaded = load_persisted_record(saved)
    assert reloaded.record.brief_effort == "low"
