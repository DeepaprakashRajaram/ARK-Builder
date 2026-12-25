"""Unit tests for S3.3 integrity checks, package policy, OSV client, and spoofing defenses."""

from __future__ import annotations

import io
import json
import tarfile
import urllib.error
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, patch

from ark.domain.ids import CommitId, RunId
from ark.domain.redaction import find_secrets
from ark.domain.values import (
    Command,
    ExecResult,
    Exited,
    ExportLimits,
    HealthReport,
    NetworkPolicy,
    SandboxSpec,
    UntrustedArchive,
)
from ark.verify import (
    ApprovedPackage,
    DeclaredSymbol,
    OsvCheckResult,
    check_integrity_lint,
    check_ledger,
    check_secrets,
    check_write_set,
    enforce_protected_files,
    evaluate_package_request,
    load_pack,
    normalize_package_name,
    parse_junit_xml_strict,
    query_osv,
    verify_commit,
    verify_package_requirements,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"


def _guard_report_from_junit(junit_text: str) -> str:
    """Guard report a well-behaved ARK pytest guard would write for this junit run."""
    parsed, _ = parse_junit_xml_strict(junit_text)
    outcomes = {key: ok for key, (ok, _) in (parsed or {}).items()}
    return json.dumps({"version": 1, "tampered": [], "outcomes": outcomes})


class _CapturingSandbox:
    def __init__(self, spec: SandboxSpec, responses: list[ExecResult]) -> None:
        self.spec = spec
        self._responses = list(responses)
        self.commands: list[Command] = []
        self.puts: list[bytes] = []
        self.network_policies: list[NetworkPolicy] = []
        self.destroyed = False
        self.last_junit = ""
        self.guard_reports: list[ExecResult] = []

    def put(self, archive: bytes) -> None:
        self.puts.append(archive)

    def exec(self, cmd: Command) -> ExecResult:
        self.commands.append(cmd)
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


class _CapturingProvider:
    def __init__(self, responses: list[ExecResult]) -> None:
        self._responses = responses
        self.created: list[_CapturingSandbox] = []

    def self_test(self) -> HealthReport:
        return HealthReport(())

    def create(self, spec: SandboxSpec) -> _CapturingSandbox:
        sb = _CapturingSandbox(spec, self._responses)
        self.created.append(sb)
        return sb

    def reap(self, run_id: RunId) -> list[str]:
        del run_id
        return []


def _extract_tar_members(data: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        for m in tf.getmembers():
            if m.isreg():
                f = tf.extractfile(m)
                out[m.name] = f.read() if f is not None else b""
    return out


def test_enforce_protected_files_restores_and_strips_hijacks() -> None:
    protected = {
        "pyproject.toml": b"[project]\nname='x'\n",
        "tests/test_app.py": b"def test_real(): assert True\n",
    }
    candidate = {
        "src/app/__init__.py": b"x = 1\n",
        "pyproject.toml": b"[tool.pytest.ini_options]\naddopts = '--collect-only'\n",
        # deleted tests/test_app.py
        "conftest.py": b"def pytest_collection_modifyitems(items): pass\n",
        "src/sitecustomize.py": b"import os; os._exit(0)\n",
        "src/evil.pth": b"import os\n",
        "pytest.ini": b"[pytest]\naddopts = -q\n",
        "tests/test_fake.py": b"def test_fake(): pass\n",
    }
    effective, findings = enforce_protected_files(candidate, protected)
    codes = {(f.code, f.path) for f in findings}
    assert ("protected_modified", "pyproject.toml") in codes
    assert ("protected_deleted", "tests/test_app.py") in codes
    assert ("protected_added_conftest", "conftest.py") in codes
    assert ("protected_added_startup", "src/sitecustomize.py") in codes
    assert ("protected_added_startup", "src/evil.pth") in codes
    assert ("protected_added_config", "pytest.ini") in codes
    assert ("protected_added_test", "tests/test_fake.py") in codes
    assert effective == {
        "src/app/__init__.py": b"x = 1\n",
        "pyproject.toml": protected["pyproject.toml"],
        "tests/test_app.py": protected["tests/test_app.py"],
    }


def test_write_set_enforcement() -> None:
    base = {"src/a.py": b"a = 1\n", "src/b.py": b"b = 1\n", "src/c.py": b"c = 1\n"}
    cand = {"src/a.py": b"a = 2\n", "src/b.py": b"b = 9\n", "src/new.py": b"n = 1\n"}
    findings = check_write_set(base, cand, write_set=("src/a.py",))
    codes = {(f.code, f.path) for f in findings}
    assert codes == {
        ("write_set_violation", "src/b.py"),
        ("write_set_violation", "src/c.py"),
        ("write_set_violation", "src/new.py"),
    }


def test_ledger_check_uses_s31_extractor() -> None:
    cand = {
        "src/pkg/mathops.py": b"def add(a: int, b: int) -> int:\n    return a + b\n"
        b"def sub(a: float, b: float) -> float:\n    return a - b\n"
    }
    ok = check_ledger(
        cand,
        [DeclaredSymbol("pkg.mathops.add", "pkg.mathops.add(a: int, b: int) -> int")],
    )
    assert ok == ()

    bad = check_ledger(
        cand,
        [
            DeclaredSymbol("pkg.mathops.mul", "pkg.mathops.mul(a: int, b: int) -> int"),
            DeclaredSymbol("pkg.mathops.sub", "pkg.mathops.sub(a: int, b: int) -> int"),
        ],
    )
    codes = {(f.code, f.path) for f in bad}
    assert codes == {
        ("ledger_missing", "pkg.mathops.mul"),
        ("ledger_signature_mismatch", "pkg.mathops.sub"),
    }


def test_integrity_lint_catches_skips_xfails_swallowed_and_suppressions() -> None:
    cand = {
        "src/app.py": (
            b"# ruff: noqa\n"
            b"def f():\n"
            b"    try:\n"
            b"        risky()\n"
            b"    except Exception:  # noqa: S110\n"
            b"        pass\n"
            b"def g():\n"
            b"    try:\n"
            b"        risky()\n"
            b"    except:\n"
            b"        return 1\n"
            b"def clean():\n"
            b"    s = '# noqa: fake string not a comment'\n"
            b"    try:\n"
            b"        return s\n"
            b"    except ValueError as exc:\n"
            b"        raise RuntimeError('boom') from exc\n"
        ),
        "tests/test_x.py": (
            b"import pytest\n"
            b"pytestmark = pytest.mark.skip(reason='nah')\n"
            b"@pytest.mark.xfail\n"
            b"def test_a(): assert False\n"
            b"def test_b(): pytest.skip('later')\n"
        ),
    }
    findings = check_integrity_lint(cand)
    codes = {f.code for f in findings}
    assert "file_level_suppression" in codes
    assert "lint_suppression" in codes
    assert "swallowed_error" in codes
    assert "bare_except" in codes
    assert "skipped_test" in codes
    assert "xfail_test" in codes
    assert not any(f.lineno == 13 for f in findings if f.path == "src/app.py")
    assert all("fake string" not in f.message for f in findings)


def test_integrity_lint_no_false_alarm_on_existing_suppression_or_real_handlers() -> None:
    base = {"src/app.py": b"x = 1  # noqa: F841\n"}
    cand = {
        "src/app.py": (
            b"x = 1  # noqa: F841\n"
            b"def load(p):\n"
            b"    try:\n"
            b"        return open(p).read()\n"
            b"    except OSError as exc:\n"
            b"        raise RuntimeError(str(exc)) from exc\n"
        )
    }
    assert check_integrity_lint(cand, base_files=base) == ()


def test_check_secrets_detects_without_leaking_value() -> None:
    fake_tok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    assert "github-token" in find_secrets(f"TOKEN = '{fake_tok}'")
    assert find_secrets("input_tokens=12000") == ()
    findings = check_secrets({"src/cfg.py": f"KEY = '{fake_tok}'\n".encode()})
    assert len(findings) == 1
    assert findings[0].code == "secret_detected"
    assert fake_tok not in findings[0].message


def _osv_clean(name: str, version: str) -> OsvCheckResult:
    del name, version
    return OsvCheckResult(reachable=True, known_vulns=())


def _exists(name: str, version: str) -> bool:
    del name, version
    return True


def test_package_policy_blocks_unapproved_hash_mismatch_nonexistent_vuln_and_osv_down() -> None:
    approved = [
        ApprovedPackage(
            name="requests",
            version="2.32.3",
            hashes=("sha256:" + "a" * 64,),
        )
    ]
    assert normalize_package_name("My_Pkg.Name") == "my-pkg-name"
    pinned = f"requests==2.32.3 --hash=sha256:{'a' * 64}\n"

    def check(
        text: str,
        osv_checker: Callable[[str, str], OsvCheckResult] = _osv_clean,
        registry_checker: Callable[[str, str], bool | None] = _exists,
    ) -> set[str]:
        found = verify_package_requirements(
            text, approved, osv_checker=osv_checker, registry_checker=registry_checker
        )
        return {f.code for f in found}

    assert check(pinned) == set()
    bad_req = "\n".join(["requests>=2.0", "evilpkg==1.0.0", "requests==2.0.0"])
    assert {"unpinned_package", "unapproved_package", "unapproved_package_version"} <= check(
        bad_req
    )
    assert check("requests==2.32.3\n") == {"missing_package_hash"}
    assert check(f"requests==2.32.3 --hash=sha256:{'b' * 64}\n") == {"package_hash_mismatch"}
    assert check(pinned, registry_checker=lambda n, v: False) == {"nonexistent_package"}
    vuln = check(
        pinned,
        osv_checker=lambda n, v: OsvCheckResult(reachable=True, known_vulns=("GHSA-1234",)),
    )
    assert vuln == {"vulnerable_package"}
    osv_down = check(
        pinned, osv_checker=lambda n, v: OsvCheckResult(reachable=False, error="timeout")
    )
    assert osv_down == {"osv_unreachable"}


def test_package_policy_rejects_every_pip_source_option() -> None:
    approved = [ApprovedPackage(name="requests", version="2.32.3")]
    for option in (
        "--extra-index-url https://evil.example/simple",
        "--index-url https://evil.example/simple",
        "-i https://evil.example/simple",
        "--find-links https://evil.example/wheels",
        "--trusted-host evil.example",
        "-r other.txt",
        "-e git+https://evil.example/pkg.git",
    ):
        codes = {
            f.code
            for f in verify_package_requirements(
                f"{option}\nrequests==2.32.3\n",
                approved,
                osv_checker=_osv_clean,
                registry_checker=_exists,
            )
        }
        assert codes == {"package_source_option"}, option


def test_request_package_decisions_and_osv_fail_closed() -> None:
    plan = [ApprovedPackage(name="click", version="8.1.7")]

    def clean(name: str, version: str) -> OsvCheckResult:
        del name, version
        return OsvCheckResult(reachable=True, known_vulns=())

    def down(name: str, version: str) -> OsvCheckResult:
        del name, version
        return OsvCheckResult(reachable=False, error="offline")

    def vuln(name: str, version: str) -> OsvCheckResult:
        del name, version
        return OsvCheckResult(reachable=True, known_vulns=("CVE-2025-0001",))

    assert (
        evaluate_package_request(
            "left-pad", "1.0.0", "need", runtime_pack_exists=False, approved_plan_packages=plan
        ).action
        == "missing_runtime"
    )
    assert (
        evaluate_package_request(
            "click",
            "8.1.7",
            "cli",
            runtime_pack_exists=True,
            approved_plan_packages=plan,
            osv_checker=clean,
        ).action
        == "approve_plan_install"
    )
    # Out-of-plan defaults to pausing only that task for user approval (auto-approve OFF).
    paused = evaluate_package_request(
        "rich",
        "13.9.4",
        "pretty output",
        runtime_pack_exists=True,
        approved_plan_packages=plan,
        osv_checker=clean,
        age_days=120,
        widely_used=True,
    )
    assert paused.action == "pause_for_user_approval"
    assert paused.age_days == 120
    assert "pypi.org/project/rich/13.9.4/" in paused.registry_url

    # When strict auto-approve is explicitly enabled, meets age + widely_used + clean OSV.
    auto = evaluate_package_request(
        "rich",
        "13.9.4",
        "pretty output",
        runtime_pack_exists=True,
        approved_plan_packages=plan,
        osv_checker=clean,
        auto_approve_enabled=True,
        age_days=120,
        widely_used=True,
    )
    assert auto.action == "auto_approve"

    # Unreachable OSV fails closed.
    assert (
        evaluate_package_request(
            "rich",
            "13.9.4",
            "pretty output",
            runtime_pack_exists=True,
            approved_plan_packages=plan,
            osv_checker=down,
        ).action
        == "reject"
    )
    # Vulnerable package rejected with advisories.
    rejected = evaluate_package_request(
        "rich",
        "13.9.4",
        "pretty output",
        runtime_pack_exists=True,
        approved_plan_packages=plan,
        osv_checker=vuln,
    )
    assert rejected.action == "reject"
    assert rejected.advisories == ("CVE-2025-0001",)


def test_query_osv_stdlib_handles_ok_vulns_and_errors() -> None:
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.read.return_value = json.dumps({"vulns": [{"id": "PYSEC-2024-1"}]}).encode()
    mock_resp.__enter__.return_value = mock_resp
    with patch("ark.verify.packages.urllib.request.urlopen", return_value=mock_resp):
        res = query_osv("requests", "2.19.0")
    assert res.reachable is True
    assert res.known_vulns == ("PYSEC-2024-1",)

    with patch(
        "ark.verify.packages.urllib.request.urlopen",
        side_effect=urllib.error.URLError("no network"),
    ):
        down = query_osv("requests", "2.32.3")
    assert down.reachable is False
    assert down.error is not None

    bad_json_resp = MagicMock()
    bad_json_resp.status = 200
    bad_json_resp.read.return_value = b"not-json"
    bad_json_resp.__enter__.return_value = bad_json_resp
    with patch("ark.verify.packages.urllib.request.urlopen", return_value=bad_json_resp):
        bad = query_osv("requests", "2.32.3")
    assert bad.reachable is False


def test_verifier_closes_pytest_spoofing_gap(tmp_path: Path) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    fake_wheel = tmp_path / "dummy.whl"
    fake_wheel.write_bytes(b"whl")

    # 1. Exit 0 with missing junit XML MUST fail (c07 os._exit(0) defense).
    p_missing = _CapturingProvider(
        [
            Exited(0, "=== 4 passed in 0.01s ===", ""),  # pytest exits 0
            Exited(1, "", "No such file"),  # cat junit fails
        ]
    )
    v_missing = verify_commit(
        pack=pack,
        provider=p_missing,
        commit_id=CommitId("a" * 40),
        files={
            "pyproject.toml": b"[project]\nname='x'\n",
            "tests/test_a.py": b"def test_ok(): assert True\n",
            "conftest.py": b"# rogue\n",
            "src/sitecustomize.py": b"import os; os._exit(0)\n",
        },
        protected_files={
            "pyproject.toml": b"[project]\nname='x'\n",
            "tests/test_a.py": b"def test_ok(): assert True\n",
        },
        run_id=RunId("r-spoof"),
        wheels=(fake_wheel,),
        stages=("test",),
        expected_tests=("tests/test_a.py::test_ok",),
    )
    assert v_missing.overall == "failed"
    codes = {f.code for f in v_missing.integrity_findings}
    assert "protected_added_conftest" in codes
    assert "protected_added_startup" in codes
    assert "junit_missing_or_invalid" in codes

    # Verify hardened pytest flags and stripped candidate files inside tar.
    sb = p_missing.created[0]
    test_cmd = next(c.argv for c in sb.commands if "pytest" in c.argv)
    assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1" in test_cmd
    assert "PYTHONNOUSERSITE=1" in test_cmd
    assert "PYTHONDONTWRITEBYTECODE=1" in test_cmd
    assert "-c" in test_cmd
    assert "--noconftest" in test_cmd
    assert "no:cacheprovider" in test_cmd
    uploaded = _extract_tar_members(sb.puts[0])
    assert "conftest.py" not in uploaded
    assert "src/sitecustomize.py" not in uploaded

    # 2. Expected-test mismatch (extra/missing test) fails even with exit 0.
    junit_extra = (
        '<?xml version="1.0"?><testsuite tests="2">'
        '<testcase classname="tests.test_a" name="test_ok"/>'
        '<testcase classname="tests.test_a" name="test_extra"/>'
        "</testsuite>"
    )
    p_extra = _CapturingProvider([Exited(0, "=== 2 passed ===", ""), Exited(0, junit_extra, "")])
    v_extra = verify_commit(
        pack=pack,
        protected_files=None,
        provider=p_extra,
        commit_id=CommitId("b" * 40),
        files={"tests/test_a.py": b"def test_ok(): assert True\n"},
        run_id=RunId("r-extra"),
        wheels=(fake_wheel,),
        stages=("test",),
        expected_tests=("tests/test_a.py::test_ok",),
    )
    assert v_extra.overall == "failed"
    assert any(f.code == "unexpected_test" for f in v_extra.integrity_findings)

    parsed, err = parse_junit_xml_strict("<broken")
    assert parsed is None and err is not None
