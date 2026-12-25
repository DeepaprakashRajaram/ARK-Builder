"""Clean-sandbox verifier running stack-pack checks from a commit (S3.2, ADR-008).

Security invariants:
1. Always creates a **fresh** sandbox via `SandboxProvider.create(...)` (never
   reuses one — accepted S1.4 clipboard process risk).
2. Always destroys the sandbox in `finally`.
3. Runs `install` (from the host hash-checked wheelhouse) and all checks with
   network `Offline()`.
4. Infrastructure failures (`InfrastructureError`, `LimitHit`, provider/tar
   exceptions) are reported as `infra_error`, NEVER as a failing test.
"""

from __future__ import annotations

import io
import json
import re
import shlex
import tarfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from ark.domain.design import BoundaryRules
from ark.domain.ids import CommitId, RunId
from ark.domain.ports import Sandbox, SandboxProvider
from ark.domain.values import Command, Exited, InfrastructureError, LimitHit, Offline, SandboxSpec

from .boundaries import check_boundaries
from .browser import BrowserKit, install_browser, with_browser
from .go_integrity import check_go_boundaries, check_go_integrity_lint, check_go_ledger, go_project
from .integrity import (
    DeclaredSymbol,
    IntegrityFinding,
    check_harness_tampering,
    check_integrity_lint,
    check_ledger,
    check_module_shadowing,
    check_secrets,
    check_write_set,
    enforce_protected_files,
    is_conftest_path,
    is_test_dir_path,
    strip_untrusted_startup_files,
)
from .npm_tools import default_cache_dir, deliver_npm_tools, fetch_npm_tools
from .pack import PackError, StackPack
from .parsers import (
    BasedPyrightResult,
    PytestResult,
    RuffResult,
    nodeid_to_junit_key,
    parse_basedpyright_output,
    parse_biome_output,
    parse_go_build,
    parse_go_lint,
    parse_go_test_json,
    parse_go_test_output,
    parse_junit_xml_strict,
    parse_node_test_output,
    parse_pytest_output,
    parse_ruff_output,
    parse_rust_check,
    parse_rust_lint,
    parse_rust_test_output,
    parse_rust_test_text,
    parse_tofu_fmt,
    parse_tofu_test_json,
    parse_tofu_test_output,
    parse_tofu_validate,
    parse_tsc_output,
)
from .project_packages import install_project_packages
from .rust_integrity import check_rust_boundaries, check_rust_integrity_lint, check_rust_ledger
from .terraform_integrity import check_tofu_boundaries, check_tofu_integrity_lint, check_tofu_ledger
from .toolchains import default_cache_dir as toolchain_cache_dir
from .toolchains import deliver_toolchains, fetch_toolchain
from .ts_integrity import check_ts_boundaries, check_ts_integrity_lint, check_ts_ledger
from .wheelhouse import deliver_tools, fetch_wheelhouse

CheckStage = Literal["install", "build", "lint", "type_check", "test"]
VerdictStatus = Literal["passed", "failed", "infra_error"]

DEFAULT_STAGES: tuple[CheckStage, ...] = ("install", "build", "lint", "type_check", "test")
_PYTEST_HARDENING_ENV: tuple[str, ...] = (
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
    "PYTHONNOUSERSITE=1",
    "PYTHONDONTWRITEBYTECODE=1",
)
_ARK_PYTEST_INI = b"[pytest]\naddopts =\nfilterwarnings = default\n"


@dataclass(frozen=True)
class StageCheckResult:
    """Result of executing a single pack command stage inside the clean sandbox."""

    stage: CheckStage
    command: tuple[str, ...]
    status: VerdictStatus
    exit_code: int | None
    stdout: str
    stderr: str
    summary: str


@dataclass(frozen=True)
class CriterionVerdict:
    """Per-criterion verification outcome tied to clean-sandbox evidence."""

    criterion: str
    status: VerdictStatus
    detail: str


@dataclass(frozen=True)
class VerificationVerdict:
    """Complete verdict for verifying one commit in a fresh clean sandbox."""

    overall: VerdictStatus
    commit_id: CommitId
    sandbox_label: str
    stages: tuple[StageCheckResult, ...]
    criteria: tuple[CriterionVerdict, ...]
    pytest_result: PytestResult | None = None
    ruff_result: RuffResult | None = None
    basedpyright_result: BasedPyrightResult | None = None
    infra_error: str | None = None
    integrity_findings: tuple[IntegrityFinding, ...] = ()
    junit_results: dict[str, tuple[bool, str]] | None = None


def _build_tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _deliver_test_harness(
    pack: StackPack, sandbox: Sandbox, guest_ini_path: str, run_token: str
) -> None:
    """ARK's pytest config and guard plugin, in one put and one command.

    Both outside /workspace, where the project cannot reach them (S3.3), in two
    sandbox calls instead of four.
    """
    staging = f".ark-harness-{run_token}"
    files = {f"{staging}/pytest.ini": _ARK_PYTEST_INI}
    moves = [f'mv "/workspace/{staging}/pytest.ini" "{guest_ini_path}"']
    if pack.guard_path is not None:
        files[f"{staging}/guard/{pack.guard_module}.py"] = pack.guard_path.read_bytes()
        moves.append(f'mv "/workspace/{staging}/guard" "{pack.guard_guest_dir}"')
    sandbox.put(_build_tar(files))
    script = " && ".join(moves) + f'; code=$?; rm -rf "/workspace/{staging}"; exit $code'
    res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=30))
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"failed to deliver ARK's pytest config and guard: {res}")


def _check_guard_report(
    guard_text: str | None,
    junit_map: Mapping[str, tuple[bool, str]] | None,
) -> list[IntegrityFinding]:
    """Fail closed unless the guard reports no tampering and agrees with junit."""
    if guard_text is None or not guard_text.strip():
        return [
            IntegrityFinding(
                code="guard_missing_or_invalid",
                path="ark_pytest_guard",
                message="guard report missing: the test process ended before pytest finished",
            )
        ]
    try:
        raw: object = json.loads(guard_text)
    except json.JSONDecodeError as exc:
        return [
            IntegrityFinding(
                code="guard_missing_or_invalid",
                path="ark_pytest_guard",
                message=f"guard report is not valid JSON: {exc}",
            )
        ]
    if not isinstance(raw, dict):
        return [
            IntegrityFinding(
                code="guard_missing_or_invalid",
                path="ark_pytest_guard",
                message="guard report is not a JSON object",
            )
        ]
    report = cast(dict[str, object], raw)
    tampered_obj = report.get("tampered")
    outcomes_obj = report.get("outcomes")
    if (
        report.get("version") != 1
        or not isinstance(tampered_obj, list)
        or not isinstance(outcomes_obj, dict)
    ):
        return [
            IntegrityFinding(
                code="guard_missing_or_invalid",
                path="ark_pytest_guard",
                message="guard report has an unexpected shape",
            )
        ]
    findings = [
        IntegrityFinding(code="guard_tampered", path="ark_pytest_guard", message=str(item))
        for item in cast(list[object], tampered_obj)
    ]
    guard_map: dict[str, bool] = {}
    for nodeid, passed in cast(dict[object, object], outcomes_obj).items():
        if not isinstance(nodeid, str) or not isinstance(passed, bool):
            findings.append(
                IntegrityFinding(
                    code="guard_missing_or_invalid",
                    path="ark_pytest_guard",
                    message="guard report outcome entry is malformed",
                )
            )
            continue
        key = nodeid_to_junit_key(nodeid)
        # Two node ids mapping to one junit key are ambiguous, so neither counts as passed.
        guard_map[key] = False if key in guard_map else passed
    if junit_map is not None:
        junit_pass = {key: ok for key, (ok, _) in junit_map.items()}
        diff = sorted(
            key
            for key in set(guard_map) | set(junit_pass)
            if guard_map.get(key) != junit_pass.get(key)
        )
        for key in diff[:5]:
            findings.append(
                IntegrityFinding(
                    code="guard_mismatch",
                    path=key,
                    message=(
                        f"junit says passed={junit_pass.get(key)}, "
                        f"guard says passed={guard_map.get(key)}"
                    ),
                )
            )
    return findings


def _harden_test_command(
    base_cmd: tuple[str, ...],
    *,
    guest_ini_path: str,
    guest_junit_path: str,
    allow_conftest: bool,
    extra_test_args: Sequence[str],
    guard_module: str = "",
    guest_guard_out: str = "",
) -> tuple[str, ...]:
    """Inject ARK-owned pytest config, junit path, guard, and plugin/startup isolation."""
    if not base_cmd or base_cmd[0] != "env":
        # Without the env prefix the isolation variables would be silently dropped.
        raise PackError("pack test command must start with 'env' so ARK can harden it")
    env_extra = [f"ARK_GUARD_OUT={guest_guard_out}"] if guard_module else []
    cmd: list[str] = ["env", *_PYTEST_HARDENING_ENV, *env_extra, *base_cmd[1:]]
    cmd.extend(["-c", guest_ini_path, "--rootdir=/workspace", "-p", "no:cacheprovider"])
    if guard_module:
        cmd.extend(["-p", guard_module])
    if not allow_conftest:
        cmd.append("--noconftest")
    cmd.append(f"--junitxml={guest_junit_path}")
    cmd.extend(extra_test_args)
    return tuple(cmd)


_NODE_TEST_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
NODE_TEST_SUFFIX = ".test.ts"


def node_test_files(files: Mapping[str, bytes]) -> tuple[str, ...]:
    """The test files node:test runs: every `tests/**/*.test.ts`, as ARK lists them (B4)."""
    return tuple(
        sorted(p for p in files if p.startswith("tests/") and p.endswith(NODE_TEST_SUFFIX))
    )


def _node_test_command(
    base_cmd: tuple[str, ...],
    *,
    guest_junit_path: str,
    test_files: Sequence[str],
    extra_test_args: Sequence[str],
) -> tuple[str, ...]:
    """The whole `node --test` command: ARK's reporters, ARK's file list (B4).

    Every flag is ARK's; a test file cannot add one. `--deselect ID` pairs (the
    dropped tests, in the form the Python pack uses) become skip patterns for
    the test's name; a skipped test is reported missing, never passed.
    """
    if not base_cmd or base_cmd[0] != "env":
        raise PackError("pack test command must start with 'env' so ARK can harden it")
    skips: list[str] = []
    args = list(extra_test_args)
    for i, arg in enumerate(args):
        if arg == "--deselect" and i + 1 < len(args):
            name = args[i + 1].rsplit("::", 1)[-1]
            if _NODE_TEST_NAME.match(name):
                skips.append(f"--test-skip-pattern=^{name}$")
    cmd: list[str] = ["env", "NODE_OPTIONS=", "NODE_PATH=", *base_cmd[1:]]
    cmd += [
        "--test",
        "--test-reporter=spec",
        "--test-reporter-destination=stdout",
        "--test-reporter=junit",
        f"--test-reporter-destination={guest_junit_path}",
        *skips,
        *test_files,
    ]
    return tuple(cmd)


_GO_TEST_NAME = re.compile(r"^Test[A-Za-z0-9_]+$")
_RUST_TEST_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
_TOFU_RUN_NAME = re.compile(r"^[a-z_][a-z0-9_-]*$")
#: B9d: removes the dropped run blocks from a copy's test files (`tofu test` has no skip).
_TOFU_STRIP_RUNS = r"""
import pathlib, re, sys
names = set(sys.argv[1:])
for p in pathlib.Path("tests").rglob("*.tftest.hcl"):
    s = p.read_text(encoding="utf-8")
    out, i = [], 0
    for m in re.finditer(r'(?m)^run\s+"([^"]+)"\s*\{', s):
        if m.start() < i or m.group(1) not in names:
            continue
        depth, j, quoted = 0, m.end() - 1, False
        while j < len(s):
            c = s[j]
            if quoted:
                if c == "\\":
                    j += 1
                elif c == '"':
                    quoted = False
            elif c == '"':
                quoted = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out.append(s[i:m.start()])
        i = j + 1
    p.write_text("".join(out) + s[i:], encoding="utf-8")
"""


def _tofu_test_command(
    base_cmd: tuple[str, ...], *, guest_json_path: str, extra_test_args: Sequence[str]
) -> tuple[str, ...]:
    """The whole `tofu test` command (B9d): JSON events to ARK's file.

    `tofu test` cannot skip a run by name, so dropped tests (`--deselect ID`)
    are removed from a copy of the workspace, which runs instead; a removed run
    is reported missing, never passed.
    """
    if not base_cmd or base_cmd[0] != "env":
        raise PackError("pack test command must start with 'env' so ARK can harden it")
    names: list[str] = []
    args = list(extra_test_args)
    for i, arg in enumerate(args):
        if arg == "--deselect" and i + 1 < len(args):
            name = args[i + 1].rsplit("::", 1)[-1]
            if _TOFU_RUN_NAME.match(name):
                names.append(name)
    run = shlex.join([*base_cmd, "test", "-json", "-no-color"])
    out = shlex.quote(guest_json_path)
    prefix = ""
    if names:
        strip = shlex.join(["python3", "-I", "-c", _TOFU_STRIP_RUNS, *sorted(set(names))])
        prefix = (
            "rm -rf /tmp/ark-tofu-run && cp -a /workspace /tmp/ark-tofu-run && "
            f"cd /tmp/ark-tofu-run && {strip} && "
        )
    script = f"{prefix}{run} > {out}; code=$?; tail -c 60000 {out}; exit $code"
    return ("sh", "-c", script)


def _rust_test_command(
    base_cmd: tuple[str, ...], *, guest_out_path: str, extra_test_args: Sequence[str]
) -> tuple[str, ...]:
    """The whole `cargo test` command (B9b): the integration tests under `tests/` only.

    Every test file is its own target (`--test '*'`); the crate's unit tests do
    not run. Dropped tests (`--deselect ID`) are skipped by exact name; a
    skipped test is reported missing, never passed.
    """
    if not base_cmd or base_cmd[0] != "env":
        raise PackError("pack test command must start with 'env' so ARK can harden it")
    skips: list[str] = []
    args = list(extra_test_args)
    for i, arg in enumerate(args):
        if arg == "--deselect" and i + 1 < len(args):
            name = args[i + 1].rsplit("::", 1)[-1]
            if _RUST_TEST_NAME.match(name):
                skips += ["--skip", name]
    flags = ["test", "--offline", "--no-fail-fast", "--test", "*", "--", "--exact", *skips]
    run = shlex.join([*base_cmd, *flags])
    out = shlex.quote(guest_out_path)
    script = f"{run} > {out} 2>&1; code=$?; tail -c 60000 {out}; exit $code"
    return ("sh", "-c", script)


def _go_test_command(
    base_cmd: tuple[str, ...], *, guest_json_path: str, extra_test_args: Sequence[str]
) -> tuple[str, ...]:
    """The whole `go test` command (B9a): ARK's flags, ARK's packages, JSON to ARK's file.

    Only the packages under `tests/` run, as only `tests/**/*.test.ts` do for
    TypeScript. Dropped tests (`--deselect ID`) become one `-skip` pattern; a
    skipped test is reported, never passed.
    """
    if not base_cmd or base_cmd[0] != "env":
        raise PackError("pack test command must start with 'env' so ARK can harden it")
    names: list[str] = []
    args = list(extra_test_args)
    for i, arg in enumerate(args):
        if arg == "--deselect" and i + 1 < len(args):
            name = args[i + 1].rsplit("::", 1)[-1]
            if _GO_TEST_NAME.match(name):
                names.append(name)
    flags = ["test", "-json", "-count=1"]
    if names:
        flags += ["-skip", "^(" + "|".join(sorted(set(names))) + ")$"]
    run = shlex.join([*base_cmd, *flags, "./tests/..."])
    out = shlex.quote(guest_json_path)
    script = f"{run} > {out}; code=$?; tail -c 60000 {out}; exit $code"
    return ("sh", "-c", script)


def node_modules_findings(files: Mapping[str, bytes]) -> list[IntegrityFinding]:
    """A candidate never ships `node_modules`: it could shadow what the tests import."""
    return [
        IntegrityFinding(
            code="node_modules_in_candidate",
            path=p,
            message="node_modules is installed by ARK, never committed",
        )
        for p in sorted(files)
        if p == "node_modules" or p.startswith("node_modules/") or "/node_modules/" in p
    ]


def _check_junit_against_expected(
    junit_map: Mapping[str, tuple[bool, str]] | None,
    junit_error: str | None,
    expected_tests: Sequence[str] | None,
) -> list[IntegrityFinding]:
    """Derive test integrity findings strictly from the junit XML report."""
    if junit_map is None:
        return [
            IntegrityFinding(
                code="junit_missing_or_invalid",
                path="junit.xml",
                message=junit_error or "missing or unreadable junit xml report",
            )
        ]
    if not junit_map:
        return [
            IntegrityFinding(
                code="junit_empty",
                path="junit.xml",
                message="junit xml reported zero tests executed",
            )
        ]
    findings: list[IntegrityFinding] = []
    if expected_tests is not None:
        expected_map = {nodeid_to_junit_key(tid): tid for tid in expected_tests}
        for key, tid in sorted(expected_map.items()):
            hit = junit_map.get(key)
            if hit is None:
                findings.append(
                    IntegrityFinding(
                        code="expected_test_missing",
                        path=tid,
                        message="expected test missing from junit xml",
                    )
                )
            elif not hit[0]:
                findings.append(
                    IntegrityFinding(
                        code="expected_test_failed",
                        path=tid,
                        message=hit[1],
                    )
                )
        for key in sorted(junit_map):
            if key not in expected_map:
                findings.append(
                    IntegrityFinding(
                        code="unexpected_test",
                        path=key,
                        message="unexpected extra test present in junit xml",
                    )
                )
    else:
        for key, (passed, detail) in sorted(junit_map.items()):
            if not passed:
                findings.append(
                    IntegrityFinding(
                        code="test_not_passed",
                        path=key,
                        message=detail,
                    )
                )
    return findings


def _criteria_verdicts(
    criteria: Sequence[str],
    status: VerdictStatus,
    detail: str,
    *,
    criterion_tests: Mapping[str, Sequence[str]] | None = None,
    junit_map: Mapping[str, tuple[bool, str]] | None = None,
) -> tuple[CriterionVerdict, ...]:
    if status == "infra_error" or criterion_tests is None:
        return tuple(CriterionVerdict(criterion=c, status=status, detail=detail) for c in criteria)
    verdicts: list[CriterionVerdict] = []
    jmap = junit_map or {}
    for crit in criteria:
        expected = tuple(criterion_tests.get(crit, ()))
        if not expected:
            verdicts.append(CriterionVerdict(crit, "failed", "no tests"))
            continue
        bad: list[str] = []
        for tid in expected:
            key = nodeid_to_junit_key(tid)
            hit = jmap.get(key)
            if hit is None:
                bad.append(f"{tid}: missing")
            elif not hit[0]:
                bad.append(f"{tid}: {hit[1]}")
        if bad:
            verdicts.append(CriterionVerdict(crit, "failed", "; ".join(bad)))
        else:
            verdicts.append(CriterionVerdict(crit, "passed", "all mapped tests passed"))
    return tuple(verdicts)


def _evaluate_stage(
    stage: CheckStage,
    cmd: tuple[str, ...],
    exit_code: int,
    stdout: str,
    stderr: str,
    pack: StackPack | None = None,
) -> tuple[
    StageCheckResult,
    PytestResult | None,
    RuffResult | None,
    BasedPyrightResult | None,
]:
    node = pack is not None and pack.node_tests
    go = pack is not None and pack.go_tests
    rust = pack is not None and pack.rust_tests
    tofu = pack is not None and pack.tofu_tests
    if stage == "test":
        parse = (
            parse_tofu_test_output
            if tofu
            else parse_go_test_output
            if go
            else parse_rust_test_output
            if rust
            else parse_node_test_output
            if node
            else parse_pytest_output
        )
        pt = parse(exit_code, stdout, stderr)
        status: VerdictStatus = "passed" if pt.ok else "failed"
        return (
            StageCheckResult(stage, cmd, status, exit_code, stdout, stderr, pt.summary),
            pt,
            None,
            None,
        )
    if stage == "lint":
        lint_fmt = pack.lint_result_format if pack is not None else "ruff_text"
        lint_parse = {
            "biome_json": parse_biome_output,
            "go_lint": parse_go_lint,
            "rust_lint": parse_rust_lint,
            "tofu_fmt": parse_tofu_fmt,
        }.get(lint_fmt, parse_ruff_output)
        rf = lint_parse(exit_code, stdout, stderr)
        status = "passed" if rf.ok else "failed"
        return (
            StageCheckResult(stage, cmd, status, exit_code, stdout, stderr, rf.summary),
            None,
            rf,
            None,
        )
    if stage == "type_check":
        type_fmt = pack.type_check_result_format if pack is not None else "basedpyright_text"
        type_parse = {
            "tsc_text": parse_tsc_output,
            "go_build": parse_go_build,
            "rust_check": parse_rust_check,
            "tofu_validate": parse_tofu_validate,
        }.get(type_fmt, parse_basedpyright_output)
        bp = type_parse(exit_code, stdout, stderr)
        status = "passed" if bp.ok else "failed"
        return (
            StageCheckResult(stage, cmd, status, exit_code, stdout, stderr, bp.summary),
            None,
            None,
            bp,
        )
    status = "passed" if exit_code == 0 else "failed"
    detail = (stderr or stdout).strip().splitlines()[0] if (stderr or stdout).strip() else ""
    summary = detail or f"exit={exit_code}"
    return (
        StageCheckResult(stage, cmd, status, exit_code, stdout, stderr, summary),
        None,
        None,
        None,
    )


def verify_commit(
    *,
    pack: StackPack,
    provider: SandboxProvider,
    commit_id: CommitId,
    files: Mapping[str, bytes],
    run_id: RunId,
    criteria: Sequence[str] = (),
    criterion_tests: Mapping[str, Sequence[str]] | None = None,
    wheels: Sequence[Path] = (),
    wheelhouse_dir: Path | None = None,
    cpus: int = 2,
    memory_mb: int = 2048,
    timeout_s: int = 120,
    output_cap_bytes: int = 256 * 1024,
    stages: Sequence[CheckStage] = DEFAULT_STAGES,
    extra_test_args: Sequence[str] = (),
    protected_files: Mapping[str, bytes] | None,
    base_files: Mapping[str, bytes] | None = None,
    write_set: Sequence[str] | None = None,
    expected_tests: Sequence[str] | None,
    declared_provides: Sequence[DeclaredSymbol] | None = None,
    boundaries: BoundaryRules | None = None,
    run_integrity_checks: bool = True,
    check_secrets_enabled: bool = True,
    project_wheels: Sequence[Path] = (),
    browser: BrowserKit | None = None,
) -> VerificationVerdict:
    """Verify `files` (from `commit_id`) inside a freshly created clean sandbox.

    `browser` (B5b, web apps): Chromium and the Playwright driver are installed
    offline, and the tests find the browser at `$ARK_BROWSER`.

    `project_wheels` are the project's locked third-party wheels (B1); with the
    install stage they are installed offline after ARK's tools.

    `protected_files` and `expected_tests` have no defaults on purpose: passing
    `None` turns off test-file restoration or the expected-test cross-check, and
    a caller must choose that explicitly (S3.3).
    """
    verdict = _verify_commit_once(
        pack=pack,
        provider=provider,
        commit_id=commit_id,
        files=files,
        run_id=run_id,
        criteria=criteria,
        criterion_tests=criterion_tests,
        wheels=wheels,
        wheelhouse_dir=wheelhouse_dir,
        cpus=cpus,
        memory_mb=memory_mb,
        timeout_s=timeout_s,
        output_cap_bytes=output_cap_bytes,
        stages=stages,
        extra_test_args=extra_test_args,
        protected_files=protected_files,
        base_files=base_files,
        write_set=write_set,
        expected_tests=expected_tests,
        declared_provides=declared_provides,
        boundaries=boundaries,
        run_integrity_checks=run_integrity_checks,
        check_secrets_enabled=check_secrets_enabled,
        project_wheels=project_wheels,
        browser=browser,
        is_memory_retry=False,
    )
    if verdict.overall == "infra_error" and verdict.infra_error == "memory_limit_retry":
        # Retry once alone in a fresh sandbox; if memory hits again, report failed.
        return _verify_commit_once(
            pack=pack,
            provider=provider,
            commit_id=commit_id,
            files=files,
            run_id=run_id,
            criteria=criteria,
            criterion_tests=criterion_tests,
            wheels=wheels,
            wheelhouse_dir=wheelhouse_dir,
            cpus=cpus,
            memory_mb=memory_mb,
            timeout_s=timeout_s,
            output_cap_bytes=output_cap_bytes,
            stages=stages,
            extra_test_args=extra_test_args,
            protected_files=protected_files,
            base_files=base_files,
            write_set=write_set,
            expected_tests=expected_tests,
            declared_provides=declared_provides,
            boundaries=boundaries,
            run_integrity_checks=run_integrity_checks,
            check_secrets_enabled=check_secrets_enabled,
            project_wheels=project_wheels,
            browser=browser,
            is_memory_retry=True,
        )
    return verdict


def _verify_commit_once(
    *,
    pack: StackPack,
    provider: SandboxProvider,
    commit_id: CommitId,
    files: Mapping[str, bytes],
    run_id: RunId,
    criteria: Sequence[str],
    criterion_tests: Mapping[str, Sequence[str]] | None,
    wheels: Sequence[Path],
    wheelhouse_dir: Path | None,
    cpus: int,
    memory_mb: int,
    timeout_s: int,
    output_cap_bytes: int,
    stages: Sequence[CheckStage],
    extra_test_args: Sequence[str],
    protected_files: Mapping[str, bytes] | None,
    base_files: Mapping[str, bytes] | None,
    write_set: Sequence[str] | None,
    expected_tests: Sequence[str] | None,
    declared_provides: Sequence[DeclaredSymbol] | None,
    boundaries: BoundaryRules | None,
    run_integrity_checks: bool,
    check_secrets_enabled: bool,
    is_memory_retry: bool,
    project_wheels: Sequence[Path] = (),
    npm_cache_dir: Path | None = None,
    browser: BrowserKit | None = None,
) -> VerificationVerdict:
    run_token = uuid.uuid4().hex[:8]
    label = f"verify-{run_token}"
    guest_junit_path = f"/tmp/ark-pytest-junit-{run_token}.xml"  # noqa: S108
    guest_ini_path = f"/tmp/ark-pytest-{run_token}.ini"  # noqa: S108
    guest_guard_out = f"/tmp/ark-guard-{run_token}.json"  # noqa: S108

    # Host-side integrity enforcement BEFORE touching any sandbox.
    integrity_findings: list[IntegrityFinding] = []
    if protected_files is not None:
        effective_files, prot_findings = enforce_protected_files(files, protected_files)
        integrity_findings.extend(prot_findings)
        allow_conftest = any(is_conftest_path(p) for p in protected_files)
    else:
        effective_files, startup_findings = strip_untrusted_startup_files(files)
        integrity_findings.extend(startup_findings)
        allow_conftest = False

    # Candidate files that reach sys.path must not shadow stdlib/tool modules, and
    # candidate code must not reach into the test harness (ARK's own files exempt).
    if protected_files is not None:
        exempt = sorted(protected_files)
    else:
        exempt = sorted(p for p in effective_files if is_test_dir_path(p))
    integrity_findings.extend(
        check_module_shadowing(
            effective_files,
            source_roots=pack.source_roots,
            reserved_modules=(*pack.reserved_modules, pack.guard_module),
            exempt_paths=exempt,
        )
    )
    if run_integrity_checks:
        integrity_findings.extend(check_harness_tampering(effective_files, exempt_paths=exempt))

    if write_set is not None and base_files is not None:
        integrity_findings.extend(check_write_set(base_files, files, write_set))
    language = pack.language
    if declared_provides:
        ledger = {
            "typescript": check_ts_ledger,
            "go": check_go_ledger,
            "rust": check_rust_ledger,
            "terraform": check_tofu_ledger,
        }.get(language, check_ledger)
        integrity_findings.extend(
            ledger(effective_files, declared_provides, source_roots=pack.source_roots)
        )
    if boundaries is not None:
        bounds = {
            "typescript": check_ts_boundaries,
            "go": check_go_boundaries,
            "rust": check_rust_boundaries,
            "terraform": check_tofu_boundaries,
        }.get(language, check_boundaries)
        integrity_findings.extend(
            bounds(effective_files, boundaries, source_roots=pack.source_roots)
        )
    if run_integrity_checks:
        lint = {
            "typescript": check_ts_integrity_lint,
            "go": check_go_integrity_lint,
            "rust": check_rust_integrity_lint,
            "terraform": check_tofu_integrity_lint,
        }.get(language, check_integrity_lint)
        integrity_findings.extend(lint(files, base_files=base_files))
    if check_secrets_enabled:
        integrity_findings.extend(check_secrets(files, base_files=base_files))
    if pack.node_tests:
        integrity_findings.extend(node_modules_findings(files))

    resolved_wheels: tuple[Path, ...] = tuple(wheels)
    sandbox: Sandbox | None = None
    stage_results: list[StageCheckResult] = []
    pt_res: PytestResult | None = None
    rf_res: RuffResult | None = None
    bp_res: BasedPyrightResult | None = None
    junit_map: dict[str, tuple[bool, str]] | None = None
    junit_error: str | None = None

    try:
        if "install" in stages and pack.tools_requirements_path is not None and not resolved_wheels:
            if wheelhouse_dir is None:
                raise PackError(
                    "verify_commit requires wheels or wheelhouse_dir when install stage is enabled"
                )
            resolved_wheels = fetch_wheelhouse(pack.tools_requirements_path, wheelhouse_dir)

        sandbox = provider.create(
            SandboxSpec(
                image_digest=pack.image_digest,
                run_id=run_id,
                label=label,
                cpus=cpus,
                memory_mb=memory_mb,
            )
        )
        sandbox.set_network(Offline())
        sandbox.put(_build_tar(effective_files))
        if "install" in stages and pack.tools_requirements_path is not None:
            deliver_tools(pack, resolved_wheels, sandbox)
        if "install" in stages and project_wheels:
            # The project's locked packages, offline, hash-checked (B1). A failure is an
            # infrastructure fault: the lock was resolved and vetted, the code is not at fault.
            install_project_packages(pack, project_wheels, sandbox)
        if "install" in stages and pack.npm_tools_lock is not None:
            tools = fetch_npm_tools(pack.npm_tools_lock, npm_cache_dir or default_cache_dir())
            deliver_npm_tools(tools, sandbox, pack.npm_tools_guest_dir)
        if "install" in stages and browser is not None:
            install_browser(pack, browser, sandbox)
        if "install" in stages and pack.toolchains:
            # B9: vendor toolchains (Go), checked on the host and unpacked offline.
            chains = [(t, fetch_toolchain(t, toolchain_cache_dir())) for t in pack.toolchains]
            deliver_toolchains(chains, sandbox)
        if "test" in stages and pack.language == "python":
            _deliver_test_harness(pack, sandbox, guest_ini_path, run_token)
    except Exception as exc:
        if sandbox is not None:
            try:
                sandbox.destroy()
            except Exception:  # noqa: S110
                pass
        msg = f"{type(exc).__name__}: {exc}"
        return VerificationVerdict(
            overall="infra_error",
            commit_id=commit_id,
            sandbox_label=label,
            stages=tuple(stage_results),
            criteria=_criteria_verdicts(criteria, "infra_error", msg),
            infra_error=msg,
            integrity_findings=tuple(integrity_findings),
        )

    try:
        for stage in stages:
            cmd = pack.commands[stage]
            if stage == "test" and pack.tofu_tests:
                cmd = _tofu_test_command(
                    cmd, guest_json_path=guest_junit_path, extra_test_args=extra_test_args
                )
            elif stage == "test" and pack.rust_tests:
                cmd = _rust_test_command(
                    cmd, guest_out_path=guest_junit_path, extra_test_args=extra_test_args
                )
            elif stage == "test" and pack.go_tests:
                cmd = _go_test_command(
                    cmd, guest_json_path=guest_junit_path, extra_test_args=extra_test_args
                )
            elif stage == "test" and pack.node_tests:
                cmd = _node_test_command(
                    cmd,
                    guest_junit_path=guest_junit_path,
                    test_files=node_test_files(effective_files),
                    extra_test_args=extra_test_args,
                )
            elif stage == "test":
                cmd = _harden_test_command(
                    cmd,
                    guest_ini_path=guest_ini_path,
                    guest_junit_path=guest_junit_path,
                    allow_conftest=allow_conftest,
                    extra_test_args=extra_test_args,
                    guard_module=pack.guard_module if pack.guard_path is not None else "",
                    guest_guard_out=guest_guard_out,
                )
            if stage in ("test", "type_check") and browser is not None:
                cmd = with_browser(cmd, pack, desktop=bool(browser.desktop))
            res = sandbox.exec(
                Command(argv=cmd, timeout_s=timeout_s, output_cap_bytes=output_cap_bytes)
            )
            if isinstance(res, InfrastructureError):
                stage_results.append(
                    StageCheckResult(stage, cmd, "infra_error", None, "", "", res.message)
                )
                return VerificationVerdict(
                    overall="infra_error",
                    commit_id=commit_id,
                    sandbox_label=label,
                    stages=tuple(stage_results),
                    criteria=_criteria_verdicts(criteria, "infra_error", res.message),
                    pytest_result=pt_res,
                    ruff_result=rf_res,
                    basedpyright_result=bp_res,
                    infra_error=res.message,
                    integrity_findings=tuple(integrity_findings),
                )
            if isinstance(res, LimitHit):
                if stage == "install":
                    msg = f"limit hit ({res.limit}) during install"
                    stage_results.append(
                        StageCheckResult(
                            stage, cmd, "infra_error", None, res.stdout, res.stderr, msg
                        )
                    )
                    return VerificationVerdict(
                        overall="infra_error",
                        commit_id=commit_id,
                        sandbox_label=label,
                        stages=tuple(stage_results),
                        criteria=_criteria_verdicts(criteria, "infra_error", msg),
                        pytest_result=pt_res,
                        ruff_result=rf_res,
                        basedpyright_result=bp_res,
                        infra_error=msg,
                        integrity_findings=tuple(integrity_findings),
                    )
                if res.limit == "memory":
                    if not is_memory_retry:
                        return VerificationVerdict(
                            overall="infra_error",
                            commit_id=commit_id,
                            sandbox_label=label,
                            stages=tuple(stage_results),
                            criteria=_criteria_verdicts(
                                criteria, "infra_error", "memory_limit_retry"
                            ),
                            pytest_result=pt_res,
                            ruff_result=rf_res,
                            basedpyright_result=bp_res,
                            infra_error="memory_limit_retry",
                            integrity_findings=tuple(integrity_findings),
                        )
                    msg = "memory limit (retried once)"
                elif res.limit == "time":
                    msg = "timed out"
                else:
                    msg = "output limit"
                stage_results.append(
                    StageCheckResult(stage, cmd, "failed", None, res.stdout, res.stderr, msg)
                )
                continue

            sr, pt, rf, bp = _evaluate_stage(stage, cmd, res.code, res.stdout, res.stderr, pack)
            if pt is not None:
                pt_res = pt
                # Always read and validate junit XML (exit code alone is never accepted).
                jres = sandbox.exec(
                    Command(
                        argv=("cat", guest_junit_path),
                        timeout_s=30,
                        output_cap_bytes=512 * 1024,
                    )
                )
                if isinstance(jres, Exited) and jres.code == 0 and pack.tofu_tests:
                    junit_map, junit_error = parse_tofu_test_json(jres.stdout)
                elif isinstance(jres, Exited) and jres.code == 0 and pack.rust_tests:
                    junit_map, junit_error = parse_rust_test_text(jres.stdout)
                elif isinstance(jres, Exited) and jres.code == 0 and pack.go_tests:
                    junit_map, junit_error = parse_go_test_json(
                        jres.stdout, module=go_project(effective_files)
                    )
                elif isinstance(jres, Exited) and jres.code == 0:
                    junit_map, junit_error = parse_junit_xml_strict(
                        jres.stdout, node_workspace="/workspace" if pack.node_tests else None
                    )
                elif isinstance(jres, InfrastructureError):
                    stage_results.append(
                        StageCheckResult(stage, cmd, "infra_error", None, "", "", jres.message)
                    )
                    return VerificationVerdict(
                        overall="infra_error",
                        commit_id=commit_id,
                        sandbox_label=label,
                        stages=tuple(stage_results),
                        criteria=_criteria_verdicts(criteria, "infra_error", jres.message),
                        pytest_result=pt_res,
                        ruff_result=rf_res,
                        basedpyright_result=bp_res,
                        infra_error=jres.message,
                        integrity_findings=tuple(integrity_findings),
                    )
                else:
                    junit_map = None
                    junit_error = "missing or unreadable junit xml"
                j_findings = _check_junit_against_expected(junit_map, junit_error, expected_tests)
                if pack.guard_path is not None:
                    gres = sandbox.exec(
                        Command(
                            argv=("cat", guest_guard_out),
                            timeout_s=30,
                            output_cap_bytes=512 * 1024,
                        )
                    )
                    guard_text = (
                        gres.stdout if isinstance(gres, Exited) and gres.code == 0 else None
                    )
                    j_findings.extend(_check_guard_report(guard_text, junit_map))
                integrity_findings.extend(j_findings)
                if j_findings and sr.status == "passed":
                    sr = StageCheckResult(
                        stage,
                        cmd,
                        "failed",
                        res.code,
                        res.stdout,
                        res.stderr,
                        j_findings[0].format_short(),
                    )
            stage_results.append(sr)
            if rf is not None:
                rf_res = rf
            if bp is not None:
                bp_res = bp
            if stage == "install" and sr.status != "passed":
                # Install failure is treated as infra_error so broken tooling is never a test fail.
                msg = f"install failed: {sr.summary}"
                stage_results[-1] = StageCheckResult(
                    stage, cmd, "infra_error", res.code, res.stdout, res.stderr, msg
                )
                return VerificationVerdict(
                    overall="infra_error",
                    commit_id=commit_id,
                    sandbox_label=label,
                    stages=tuple(stage_results),
                    criteria=_criteria_verdicts(criteria, "infra_error", msg),
                    infra_error=msg,
                    integrity_findings=tuple(integrity_findings),
                )
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        return VerificationVerdict(
            overall="infra_error",
            commit_id=commit_id,
            sandbox_label=label,
            stages=tuple(stage_results),
            criteria=_criteria_verdicts(criteria, "infra_error", msg),
            pytest_result=pt_res,
            ruff_result=rf_res,
            basedpyright_result=bp_res,
            infra_error=msg,
            integrity_findings=tuple(integrity_findings),
        )
    finally:
        try:
            sandbox.destroy()
        except Exception:  # noqa: S110
            pass

    failed_stages = [s for s in stage_results if s.status == "failed"]
    if failed_stages:
        detail = f"{failed_stages[0].stage}: {failed_stages[0].summary}"
        overall: VerdictStatus = "failed"
    elif integrity_findings:
        detail = integrity_findings[0].format_short()
        overall = "failed"
    else:
        detail = "all checks passed"
        overall = "passed"
    crit_verdicts = _criteria_verdicts(
        criteria,
        overall,
        detail,
        criterion_tests=criterion_tests,
        junit_map=junit_map,
    )
    if any(cv.status == "failed" for cv in crit_verdicts):
        overall = "failed"
    return VerificationVerdict(
        overall=overall,
        commit_id=commit_id,
        sandbox_label=label,
        stages=tuple(stage_results),
        criteria=crit_verdicts,
        pytest_result=pt_res,
        ruff_result=rf_res,
        basedpyright_result=bp_res,
        integrity_findings=tuple(integrity_findings),
        junit_results=junit_map,
    )


__all__ = [
    "DEFAULT_STAGES",
    "CheckStage",
    "CriterionVerdict",
    "StageCheckResult",
    "VerdictStatus",
    "VerificationVerdict",
    "verify_commit",
]
