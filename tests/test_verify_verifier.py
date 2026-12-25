"""Unit tests for S3.2 result parsers and clean-sandbox verifier (offline)."""

from __future__ import annotations

import json
from pathlib import Path

from ark.domain.ids import CommitId, RunId
from ark.domain.values import (
    Command,
    ExecResult,
    Exited,
    ExportLimits,
    HealthReport,
    InfrastructureError,
    LimitHit,
    NetworkPolicy,
    Offline,
    SandboxSpec,
    UntrustedArchive,
)
from ark.verify import (
    load_pack,
    parse_basedpyright_output,
    parse_junit_xml_strict,
    parse_pytest_output,
    parse_ruff_output,
    verify_commit,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"


def _guard_report_from_junit(junit_text: str) -> str:
    """Guard report a well-behaved ARK pytest guard would write for this junit run."""
    parsed, _ = parse_junit_xml_strict(junit_text)
    outcomes = {key: ok for key, (ok, _) in (parsed or {}).items()}
    return json.dumps({"version": 1, "tampered": [], "outcomes": outcomes})


class _ScriptedSandbox:
    def __init__(self, spec: SandboxSpec, responses: list[ExecResult]) -> None:
        self.spec = spec
        self._responses = list(responses)
        self.commands: list[Command] = []
        self.network_policies: list[NetworkPolicy] = []
        self.destroyed = False
        self.last_junit = ""
        self.guard_reports: list[ExecResult] = []

    def put(self, archive: bytes) -> None:
        del archive

    def exec(self, cmd: Command) -> ExecResult:
        self.commands.append(cmd)
        # Helper `mv` calls for lockfile/wheelhouse/guard delivery always succeed.
        if cmd.argv and cmd.argv[0] in ("mv", "sh"):
            return Exited(0, "", "")
        if cmd.argv[:1] == ("cat",) and "ark-guard-" in cmd.argv[1]:
            if self.guard_reports:
                return self.guard_reports.pop(0)
            return Exited(0, _guard_report_from_junit(self.last_junit), "")
        if not self._responses:
            return Exited(0, "", "")
        res = self._responses.pop(0)
        if cmd.argv[:1] == ("cat",) and isinstance(res, Exited):
            self.last_junit = res.stdout
        return res

    def get(self, include: object, limits: ExportLimits) -> UntrustedArchive:
        del include, limits
        return UntrustedArchive(b"")

    def set_network(self, policy: NetworkPolicy) -> None:
        self.network_policies.append(policy)

    def destroy(self) -> None:
        self.destroyed = True


class _ScriptedProvider:
    def __init__(
        self,
        responses_per_create: list[list[ExecResult]],
        *,
        fail_create: Exception | None = None,
    ) -> None:
        self._queue = list(responses_per_create)
        self._fail_create = fail_create
        self.created: list[_ScriptedSandbox] = []

    def self_test(self) -> HealthReport:
        return HealthReport(())

    def create(self, spec: SandboxSpec) -> _ScriptedSandbox:
        if self._fail_create is not None:
            raise self._fail_create
        resps = self._queue.pop(0) if self._queue else []
        sb = _ScriptedSandbox(spec, resps)
        self.created.append(sb)
        return sb

    def reap(self, run_id: RunId) -> list[str]:
        del run_id
        return []


def test_parse_pytest_output_strict() -> None:
    ok = parse_pytest_output(0, "=== 5 passed in 0.12s ===")
    assert ok.ok is True and ok.passed == 5 and ok.failed == 0

    skipped = parse_pytest_output(0, "=== 4 passed, 1 skipped in 0.12s ===")
    assert skipped.ok is False and skipped.skipped == 1

    none_ran = parse_pytest_output(0, "=== no tests ran in 0.01s ===")
    assert none_ran.ok is False and none_ran.no_tests is True

    failed = parse_pytest_output(1, "=== 3 passed, 2 failed in 0.12s ===")
    assert failed.ok is False and failed.passed == 3 and failed.failed == 2


def test_parse_ruff_output() -> None:
    assert parse_ruff_output(0, "All checks passed!").ok is True
    bad = parse_ruff_output(1, "src/a.py:1:1: F401 unused import\nFound 1 error.")
    assert bad.ok is False and bad.issue_count == 1
    assert parse_ruff_output(1, "").ok is False


def test_parse_basedpyright_output() -> None:
    ok = parse_basedpyright_output(0, "0 errors, 0 warnings, 0 notes")
    assert ok.ok is True and ok.errors == 0
    bad = parse_basedpyright_output(1, "src/a.py:3:1 - error: bad\n1 error, 0 warnings, 0 notes")
    assert bad.ok is False and bad.errors == 1
    warn_only = parse_basedpyright_output(0, "0 errors, 2 warnings, 1 note")
    assert warn_only.ok is True and warn_only.warnings == 2 and warn_only.notes == 1


def test_verify_commit_always_creates_fresh_sandbox_and_sets_offline(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")
    junit_ok = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" errors="0" failures="0" skipped="0" tests="1">
  <testcase classname="tests.test_app" name="test_ok" time="0.01"/>
</testsuite>"""
    all_pass = [
        Exited(0, "", ""),  # install
        Exited(0, "", ""),  # build
        Exited(0, "All checks passed!", ""),  # lint
        Exited(0, "0 errors, 0 warnings, 0 notes", ""),  # type_check
        Exited(0, "=== 2 passed in 0.02s ===", ""),  # test
        Exited(0, junit_ok, ""),  # cat junit xml
    ]
    provider = _ScriptedProvider([list(all_pass), list(all_pass)])

    v1 = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=provider,
        commit_id=CommitId("a" * 40),
        files={"src/app/__init__.py": b"x = 1\n"},
        run_id=RunId("r1"),
        criteria=("c1", "c2"),
        wheels=(fake_wheel,),
    )
    v2 = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=provider,
        commit_id=CommitId("b" * 40),
        files={"src/app/__init__.py": b"x = 2\n"},
        run_id=RunId("r1"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v1.overall == "passed"
    assert v2.overall == "passed"
    assert [c.status for c in v1.criteria] == ["passed", "passed"]
    assert len(provider.created) == 2
    assert provider.created[0] is not provider.created[1]
    assert provider.created[0].spec.label != provider.created[1].spec.label
    for sb in provider.created:
        assert sb.destroyed is True
        assert sb.network_policies == [Offline()]


def test_verify_commit_reports_infra_error_not_failed_test(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")

    # 1. Sandbox creation raises
    p_create = _ScriptedProvider([], fail_create=RuntimeError("sbx daemon down"))
    v_create = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_create,
        commit_id=CommitId("a" * 40),
        files={},
        run_id=RunId("r1"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v_create.overall == "infra_error"
    assert v_create.criteria[0].status == "infra_error"
    assert v_create.infra_error and "sbx daemon down" in v_create.infra_error

    # 2. Exec returns InfrastructureError during test stage
    p_exec = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),  # install
                Exited(0, "", ""),  # build
                Exited(0, "All checks passed!", ""),  # lint
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),  # type_check
                InfrastructureError("vm vanished"),
            ]
        ]
    )
    v_exec = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_exec,
        commit_id=CommitId("a" * 40),
        files={},
        run_id=RunId("r1"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v_exec.overall == "infra_error"
    assert p_exec.created[0].destroyed is True

    # 3. LimitHit("time") during test stage is a candidate failure, not infra_error
    p_lim = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                LimitHit("time"),
            ]
        ]
    )
    v_lim = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_lim,
        commit_id=CommitId("a" * 40),
        files={},
        run_id=RunId("r1"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v_lim.overall == "failed"
    assert v_lim.stages[-1].summary == "timed out"
    assert p_lim.created[0].destroyed is True

    # 4. Install failure is infra_error, not test failure
    p_inst = _ScriptedProvider([[Exited(1, "", "wheel missing")]])
    v_inst = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_inst,
        commit_id=CommitId("a" * 40),
        files={},
        run_id=RunId("r1"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v_inst.overall == "infra_error"
    assert p_inst.created[0].destroyed is True


def test_verify_commit_reports_failed_when_test_fails(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")
    provider = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                Exited(1, "=== 1 failed, 2 passed in 0.05s ===", ""),
            ]
        ]
    )
    verdict = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=provider,
        commit_id=CommitId("c" * 40),
        files={},
        run_id=RunId("r1"),
        criteria=("works",),
        wheels=(fake_wheel,),
    )
    assert verdict.overall == "failed"
    assert verdict.criteria[0].status == "failed"
    assert "test:" in verdict.criteria[0].detail
    assert verdict.pytest_result is not None and verdict.pytest_result.failed == 1
    assert provider.created[0].destroyed is True


# ---------------------------------------------------------------------------
# S3.2 review fixes (tests written first — must fail before the fix)
# ---------------------------------------------------------------------------


def test_limit_hit_time_and_output_are_failed_not_infra_error(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")

    # Infinite loop (time limit during test) -> failed, detail says "timed out"
    p_time = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                LimitHit("time"),
            ]
        ]
    )
    v_time = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_time,
        commit_id=CommitId("d" * 40),
        files={},
        run_id=RunId("r-time"),
        criteria=("no_hang",),
        wheels=(fake_wheel,),
    )
    assert v_time.overall == "failed"
    assert "timed out" in v_time.stages[-1].summary.lower()
    assert v_time.infra_error is None

    # Output flood (output limit during test) -> failed, detail says "output limit"
    p_out = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                LimitHit("output"),
            ]
        ]
    )
    v_out = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_out,
        commit_id=CommitId("e" * 40),
        files={},
        run_id=RunId("r-out"),
        criteria=("bounded_output",),
        wheels=(fake_wheel,),
    )
    assert v_out.overall == "failed"
    assert "output limit" in v_out.stages[-1].summary.lower()
    assert v_out.infra_error is None


def test_limit_hit_memory_retries_once_then_fails_or_passes(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")

    # Fails with memory twice -> overall failed (not infra_error), 2 sandboxes created
    p_mem_fail = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                LimitHit("memory"),
            ],
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                LimitHit("memory"),
            ],
        ]
    )
    v_mem_fail = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_mem_fail,
        commit_id=CommitId("f" * 40),
        files={},
        run_id=RunId("r-mem-fail"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v_mem_fail.overall == "failed"
    assert "memory" in v_mem_fail.stages[-1].summary.lower()
    assert len(p_mem_fail.created) == 2

    # Hits memory once, passes on retry -> overall passed, 2 sandboxes created
    p_mem_ok = _ScriptedProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                LimitHit("memory"),
            ],
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                Exited(0, "=== 1 passed in 0.01s ===", ""),
                Exited(
                    0,
                    '<?xml version="1.0"?><testsuite tests="1">'
                    '<testcase classname="tests.test_x" name="test_one"/></testsuite>',
                    "",
                ),
            ],
        ]
    )
    v_mem_ok = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=p_mem_ok,
        commit_id=CommitId("1" * 40),
        files={},
        run_id=RunId("r-mem-ok"),
        criteria=("c1",),
        wheels=(fake_wheel,),
    )
    assert v_mem_ok.overall == "passed"
    assert len(p_mem_ok.created) == 2


def test_per_criterion_verdicts_from_junit_xml_differ_and_unmapped_fails(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")
    junit_xml = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" errors="0" failures="1" skipped="0" tests="2">
  <testcase classname="test_app" name="test_alpha" time="0.01"/>
  <testcase classname="test_app" name="test_beta" time="0.01">
    <failure message="boom">AssertionError: boom</failure>
  </testcase>
</testsuite>"""

    class _JunitSandbox(_ScriptedSandbox):
        def exec(self, cmd: Command) -> ExecResult:
            if cmd.argv and cmd.argv[0] == "cat":
                return Exited(0, junit_xml, "")
            return super().exec(cmd)

    class _JunitProvider(_ScriptedProvider):
        def create(self, spec: SandboxSpec) -> _ScriptedSandbox:
            sb = _JunitSandbox(spec, self._queue.pop(0))
            self.created.append(sb)
            return sb

    provider = _JunitProvider(
        [
            [
                Exited(0, "", ""),  # install
                Exited(0, "", ""),  # build
                Exited(0, "All checks passed!", ""),  # lint
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),  # type_check
                Exited(1, "=== 1 failed, 1 passed in 0.02s ===", ""),  # test
            ]
        ]
    )
    verdict = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=provider,
        commit_id=CommitId("2" * 40),
        files={},
        run_id=RunId("r-junit"),
        criteria=("crit_alpha", "crit_beta", "crit_unmapped"),
        criterion_tests={
            "crit_alpha": ("test_app::test_alpha",),
            "crit_beta": ("test_app::test_beta",),
        },
        wheels=(fake_wheel,),
    )
    by_crit = {c.criterion: c for c in verdict.criteria}
    assert by_crit["crit_alpha"].status == "passed"
    assert by_crit["crit_beta"].status == "failed"
    assert by_crit["crit_unmapped"].status == "failed"
    assert "no tests" in by_crit["crit_unmapped"].detail.lower()
    assert verdict.overall == "failed"
    # Verify --junitxml points outside /workspace
    test_cmd = next(c.argv for c in provider.created[0].commands if "pytest" in c.argv)
    assert any(arg.startswith("--junitxml=/tmp/") for arg in test_cmd)


def test_junit_matching_is_exact_no_short_name_fallback_or_ambiguity(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")
    junit_xml = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" errors="0" failures="2" skipped="0" tests="6">
  <testcase classname="tests.test_decoy" name="test_basic" time="0.01"/>
  <testcase classname="tests.test_real" name="test_basic" time="0.01">
    <failure message="wrong">AssertionError: wrong</failure>
  </testcase>
  <testcase classname="tests.test_cls.TestSuite" name="test_method" time="0.01"/>
  <testcase classname="tests.test_param" name="test_case[fast]" time="0.01"/>
  <testcase classname="tests.test_dup" name="test_same" time="0.01"/>
  <testcase classname="tests.test_dup" name="test_same" time="0.01">
    <failure message="dup">AssertionError: dup</failure>
  </testcase>
</testsuite>"""

    class _ExactJunitSandbox(_ScriptedSandbox):
        def exec(self, cmd: Command) -> ExecResult:
            if cmd.argv and cmd.argv[0] == "cat":
                return Exited(0, junit_xml, "")
            return super().exec(cmd)

    class _ExactJunitProvider(_ScriptedProvider):
        def create(self, spec: SandboxSpec) -> _ScriptedSandbox:
            sb = _ExactJunitSandbox(spec, self._queue.pop(0))
            self.created.append(sb)
            return sb

    provider = _ExactJunitProvider(
        [
            [
                Exited(0, "", ""),
                Exited(0, "", ""),
                Exited(0, "All checks passed!", ""),
                Exited(0, "0 errors, 0 warnings, 0 notes", ""),
                Exited(1, "=== 2 failed, 4 passed in 0.02s ===", ""),
            ]
        ]
    )
    verdict = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=provider,
        commit_id=CommitId("3" * 40),
        files={},
        run_id=RunId("r-exact-junit"),
        criteria=(
            "decoy_ok",
            "real_fail",
            "lookalike_missing",
            "class_ok",
            "param_ok",
            "dup_ambiguous",
        ),
        criterion_tests={
            "decoy_ok": ("tests/test_decoy.py::test_basic",),
            "real_fail": ("tests/test_real.py::test_basic",),
            "lookalike_missing": ("tests/test_other.py::test_basic",),
            "class_ok": ("tests/test_cls.py::TestSuite::test_method",),
            "param_ok": ("tests/test_param.py::test_case[fast]",),
            "dup_ambiguous": ("tests/test_dup.py::test_same",),
        },
        wheels=(fake_wheel,),
    )
    by_crit = {c.criterion: c for c in verdict.criteria}
    assert by_crit["decoy_ok"].status == "passed"
    assert by_crit["real_fail"].status == "failed"
    assert by_crit["lookalike_missing"].status == "failed"
    assert "missing" in by_crit["lookalike_missing"].detail.lower()
    assert by_crit["class_ok"].status == "passed"
    assert by_crit["param_ok"].status == "passed"
    assert by_crit["dup_ambiguous"].status == "failed"
    assert "ambiguous" in by_crit["dup_ambiguous"].detail.lower()


def test_a_task_that_crosses_an_approved_module_boundary_fails_verification(
    tmp_path: Path,
) -> None:
    """S4.3 exit criterion (FR-46): the design's import rules are enforced on every task."""
    from ark.domain.design import BoundaryRules, ModuleRule
    from ark.verify.verifier import VerificationVerdict

    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")
    junit_ok = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" errors="0" failures="0" skipped="0" tests="1">
  <testcase classname="tests.test_app" name="test_ok" time="0.01"/>
</testsuite>"""
    all_pass = [
        Exited(0, "", ""),
        Exited(0, "", ""),
        Exited(0, "All checks passed!", ""),
        Exited(0, "0 errors, 0 warnings, 0 notes", ""),
        Exited(0, "=== 1 passed in 0.02s ===", ""),
        Exited(0, junit_ok, ""),
    ]
    rules = BoundaryRules(
        (
            ModuleRule("cli", "books.cli", "command line", ("core",)),
            ModuleRule("core", "books.core", "the logic"),
        )
    )
    allowed = {
        "src/books/__init__.py": b"",
        "src/books/cli.py": b"from books.core import add\n",
        "src/books/core.py": b"def add() -> None: ...\n",
    }
    crossing = {**allowed, "src/books/core.py": b"from books import cli\n"}
    provider = _ScriptedProvider([list(all_pass), list(all_pass)])

    def run(commit: str, files: dict[str, bytes]) -> VerificationVerdict:
        return verify_commit(
            pack=pack,
            protected_files=None,
            expected_tests=None,
            provider=provider,
            commit_id=CommitId(commit * 40),
            files=files,
            run_id=RunId("r1"),
            wheels=(fake_wheel,),
            boundaries=rules,
        )

    ok = run("a", allowed)
    bad = run("b", crossing)
    assert ok.overall == "passed"
    assert bad.overall == "failed"
    assert [f.code for f in bad.integrity_findings] == ["module_boundary"]
    assert "books.cli" in bad.integrity_findings[0].message
