"""Unit tests for `ark.domain.patterns` and `ark.adapters.docker_sandbox` (no daemon)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import (
    DEFAULT_SHELL_KIT,
    SbxSandbox,
    SbxSandboxProvider,
    check_sandbox_health,
)
from ark.adapters.docker_sandbox.doctor import check_global_deny_all, parse_settings_json
from ark.adapters.docker_sandbox.provider import build_sandbox_name, resolve_kit_ref
from ark.domain.ids import RunId
from ark.domain.patterns import matches_any
from ark.domain.values import AllowDomains, Command, Exited, InfrastructureError, SandboxSpec


class _FakeRunner:
    def __init__(self, responses: list[subprocess.CompletedProcess[bytes]]) -> None:
        self._responses = list(responses)
        self.calls: list[list[str]] = []

    def run(
        self,
        args: list[str],
        *,
        stdin_bytes: bytes | None = None,
        timeout_s: float = 60.0,
    ) -> subprocess.CompletedProcess[bytes]:
        del stdin_bytes, timeout_s
        self.calls.append(args)
        if not self._responses:
            return subprocess.CompletedProcess(args, 0, b"", b"")
        return self._responses.pop(0)

    def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
        raise AssertionError(f"unexpected popen: {args}, stdin_pipe={stdin_pipe}")


def test_patterns_literal_bracket_and_dir_prefix_and_many_stars() -> None:
    assert matches_any("a[0].py", ["a[0].py"]) is True
    assert matches_any("a0.py", ["a[0].py"]) is False
    assert matches_any("src", ["src/**"]) is True
    assert matches_any("src/a.py", ["src/**"]) is True
    deep = "/".join(f"d{i}" for i in range(30)) + "/f.py"
    pat = "/**/".join(["*"] * 8).lstrip("/")
    assert matches_any(deep, [pat]) is True


def test_resolve_kit_ref_requires_pinned_digest() -> None:
    pinned = DEFAULT_SHELL_KIT
    assert resolve_kit_ref(pinned) == pinned
    for bad in (
        "sha256:contract",
        "docker.io/sbx/shell:latest",
        "evil@sha256:zz",
        "evil@sha256:" + "a" * 63,
    ):
        with pytest.raises(ValueError, match="pinned"):
            resolve_kit_ref(bad)


def test_build_sandbox_name_uses_ark_prefix_and_run_id() -> None:
    name = build_sandbox_name(RunId("Run_01/Alpha"), 3)
    parts = name.split("-")
    assert parts[0] == "ark"
    assert len(parts[1]) == 12
    assert int(parts[1], 16) >= 0
    assert parts[2] == "3"
    assert len(name) <= 63


def test_doctor_checks_settings_policy_and_disk(tmp_path: Path) -> None:
    good_settings = json.dumps(
        {
            "browser.enabled": False,
            "sandbox.fuse": False,
            "skills.defaultMode": "off",
            "ssh.agentForwardingEnabled": False,
            "model.server.enabled": False,
            "telemetry.disabled": True,
        }
    )
    good_policy = json.dumps(
        {
            "rules": [
                {
                    "id": "default-deny-all",
                    "scope": "global",
                    "status": "active",
                    "resource_type": "network",
                    "decision": "deny",
                    "resources": ["**"],
                }
            ]
        }
    )

    def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[2:4] == ["daemon", "status"]:
            return subprocess.CompletedProcess(argv, 0, "Status: running\n", "")
        if argv[2:4] == ["settings", "ls"]:
            return subprocess.CompletedProcess(argv, 0, good_settings, "")
        if argv[2:4] == ["policy", "ls"]:
            return subprocess.CompletedProcess(argv, 0, good_policy, "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected")

    ok_report = check_sandbox_health(
        run=_run, state_dir=tmp_path, disk_gb_fn=lambda _: 40.0, ram_gb_fn=lambda: 5.0
    )
    assert ok_report.ok is True

    low_disk = check_sandbox_health(
        run=_run, state_dir=tmp_path, disk_gb_fn=lambda _: 10.0, ram_gb_fn=lambda: 5.0
    )
    assert low_disk.ok is False


def test_policy_and_settings_parsers_reject_unsafe_config() -> None:
    assert parse_settings_json('[{"key": "sandbox.fuse", "value": true}]') == {"sandbox.fuse": True}
    bad_allow = json.dumps(
        {
            "rules": [
                {
                    "id": "allow-all",
                    "scope": "global",
                    "status": "active",
                    "resource_type": "network",
                    "decision": "allow",
                    "resources": ["**"],
                }
            ]
        }
    )
    assert check_global_deny_all(bad_allow).ok is False


def test_create_retries_once_on_windows_file_lock() -> None:
    runner = _FakeRunner(
        [
            subprocess.CompletedProcess([], 1, b"", b"being used by another process"),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
        ]
    )
    provider = SbxSandboxProvider(runner=runner)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r1"), "box"))
    expected_prefix = build_sandbox_name(RunId("r1"), 1).rsplit("-", 1)[0] + "-"
    assert sbx.name.startswith(expected_prefix)


def test_destroy_refuses_daemon_restart_if_foreign_sandbox_exists() -> None:
    runner = _FakeRunner(
        [
            subprocess.CompletedProcess([], 1, b"", b"rm hung"),
            subprocess.CompletedProcess(
                [], 0, b'[{"name": "ark-r1-1"}, {"name": "other-box"}]', b""
            ),
            subprocess.CompletedProcess(
                [], 0, b'[{"name": "ark-r1-1"}, {"name": "other-box"}]', b""
            ),
        ]
    )
    provider = SbxSandboxProvider(runner=runner, destroy_timeout_s=0.0)
    with pytest.raises(RuntimeError, match="non-ARK sandboxes"):
        provider.destroy_sandbox("ark-r1-1")


def test_set_network_rejects_port_in_domain() -> None:
    runner = _FakeRunner([subprocess.CompletedProcess([], 0, b'{"rules": []}', b"")])
    provider = SbxSandboxProvider(runner=runner)
    from ark.adapters.docker_sandbox.provider import SbxSandbox

    sbx = SbxSandbox("ark-r1-1", provider, runner)
    with pytest.raises(ValueError, match="port 443"):
        sbx.set_network(AllowDomains(frozenset({"pypi.org:80"})))


def test_exit_125_disambiguation_uses_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeProc:
        def __init__(self, rc: int) -> None:
            import io

            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"err")
            self._rc = rc

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return self._rc

        def kill(self) -> None:
            pass

    class _ProbeRunner(_FakeRunner):
        def __init__(self, probe_rc: int) -> None:
            super().__init__([])
            self._probe_rc = probe_rc

        def run(
            self,
            args: list[str],
            *,
            stdin_bytes: bytes | None = None,
            timeout_s: float = 60.0,
        ) -> subprocess.CompletedProcess[bytes]:
            del stdin_bytes, timeout_s
            self.calls.append(args)
            if "/usr/bin/true" in args:
                return subprocess.CompletedProcess(args, self._probe_rc, b"", b"")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            return _FakeProc(125)  # type: ignore[return-value]

    del monkeypatch
    from ark.adapters.docker_sandbox.provider import SbxSandbox

    provider_ok = SbxSandboxProvider(runner=_ProbeRunner(0))
    res_ok = SbxSandbox("ark-r1-1", provider_ok, provider_ok.runner).exec(
        Command(("sh", "-c", "exit 125"))
    )
    assert isinstance(res_ok, Exited) and res_ok.code == 125

    provider_bad = SbxSandboxProvider(runner=_ProbeRunner(125))
    res_bad = SbxSandbox("ark-r1-1", provider_bad, provider_bad.runner).exec(Command(("true",)))
    assert isinstance(res_bad, InfrastructureError)


def test_exec_uses_absolute_root_env_and_paths() -> None:
    import io

    recorded: list[list[str]] = []

    class _Proc:
        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

        def kill(self) -> None:
            pass

    class _Runner(_FakeRunner):
        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del stdin_pipe
            recorded.append(args)
            return _Proc()  # type: ignore[return-value]

    from ark.adapters.docker_sandbox.provider import SbxSandbox

    provider = SbxSandboxProvider(runner=_Runner([]))
    res = SbxSandbox("ark-r1-1", provider, provider.runner).exec(Command(("true",)))
    assert res == Exited(0, "", "", False)
    cmd_args = recorded[0]
    assert cmd_args[0:4] == ["exec", "-u", "root", "-w"]
    env_idx = cmd_args.index("/usr/bin/env")
    assert cmd_args[env_idx + 1] == "-i"
    assert "/usr/bin/setpriv" in cmd_args
    assert "/usr/bin/bash" in cmd_args


def test_set_network_offline_removes_sandbox_id_rules_and_verifies() -> None:
    from ark.adapters.docker_sandbox.provider import SbxSandbox
    from ark.domain.values import Offline

    ls_with_rule = json.dumps(
        {
            "rules": [
                {
                    "id": "rule-1",
                    "scope": "sandbox:ark-r1-1",
                    "sandbox_id": "ark-r1-1",
                    "resource_type": "network",
                    "decision": "allow",
                    "status": "active",
                }
            ]
        }
    ).encode("utf-8")
    runner = _FakeRunner(
        [
            subprocess.CompletedProcess([], 0, ls_with_rule, b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
        ]
    )
    provider = SbxSandboxProvider(runner=runner)
    SbxSandbox("ark-r1-1", provider, runner).set_network(Offline())
    assert any(call[:3] == ["policy", "rm", "network"] for call in runner.calls)

    # If rule remains after rm, set_network(Offline()) must raise RuntimeError
    runner_stuck = _FakeRunner(
        [
            subprocess.CompletedProcess([], 0, ls_with_rule, b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, ls_with_rule, b""),
        ]
    )
    provider_stuck = SbxSandboxProvider(runner=runner_stuck)
    with pytest.raises(RuntimeError, match="allow rule"):
        SbxSandbox("ark-r1-1", provider_stuck, runner_stuck).set_network(Offline())


def test_destroy_restarts_daemon_when_rm_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    def _noop_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("ark.adapters.docker_sandbox.provider.time.sleep", _noop_sleep)

    class _HangRunner(_FakeRunner):
        def __init__(self) -> None:
            super().__init__([])
            self.rm_calls = 0

        def run(
            self,
            args: list[str],
            *,
            stdin_bytes: bytes | None = None,
            timeout_s: float = 60.0,
        ) -> subprocess.CompletedProcess[bytes]:
            del stdin_bytes
            self.calls.append(args)
            if args[:2] == ["rm", "-f"]:
                assert timeout_s <= 30.0
                self.rm_calls += 1
                if self.rm_calls == 1:
                    raise subprocess.TimeoutExpired(args, timeout_s)
                return subprocess.CompletedProcess(args, 0, b"", b"")
            if args[:2] == ["ls", "--json"]:
                if self.rm_calls == 1:
                    return subprocess.CompletedProcess(args, 0, b'[{"name": "ark-r1-1"}]', b"")
                return subprocess.CompletedProcess(args, 0, b"[]", b"")
            return subprocess.CompletedProcess(args, 0, b"", b"")

    runner = _HangRunner()
    provider = SbxSandboxProvider(runner=runner, destroy_timeout_s=0.0)
    provider.destroy_sandbox("ark-r1-1")
    assert ["daemon", "restart"] in runner.calls


def test_get_enforces_export_limits_from_host_tar_not_guest_sizes() -> None:
    import io
    import tarfile

    from ark.adapters.docker_sandbox.provider import SbxSandbox
    from ark.domain.errors import ExportRefused
    from ark.domain.values import ExportLimits

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        data = b"x" * 2048
        info = tarfile.TarInfo(name="big.bin")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    big_tar = buf.getvalue()

    class _Proc:
        def __init__(self, out: bytes) -> None:
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(out)
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    class _LyingRunner(_FakeRunner):
        def __init__(self) -> None:
            super().__init__([])
            self._outs = [b'[["big.bin", 1]]', big_tar]

        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            return _Proc(self._outs.pop(0))  # type: ignore[return-value]

    # Guest python3 lies and says big.bin is 1 byte, while actual tar has 2048 bytes (> 1024).
    runner = _LyingRunner()
    provider = SbxSandboxProvider(runner=runner)
    sbx = SbxSandbox("ark-r1-1", provider, runner)
    with pytest.raises(ExportRefused, match="max_file_bytes"):
        sbx.get(["**"], ExportLimits(max_file_bytes=1024, max_total_bytes=4096))


def test_get_rejects_malformed_guest_inventory() -> None:
    import io

    from ark.adapters.docker_sandbox.provider import SbxSandbox
    from ark.domain.errors import ExportRefused
    from ark.domain.values import ExportLimits

    class _Proc:
        def __init__(self) -> None:
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"not-json{")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    class _BadInvRunner(_FakeRunner):
        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            return _Proc()  # type: ignore[return-value]

    runner = _BadInvRunner([])
    provider = SbxSandboxProvider(runner=runner)
    sbx = SbxSandbox("ark-r1-1", provider, runner)
    with pytest.raises(ExportRefused, match="malformed"):
        sbx.get(["**"], ExportLimits())


def test_reap_matches_exact_run_id_hash_even_for_long_ids_and_prefixes() -> None:
    long_id = RunId("very-long-run-identifier-1234567890-abcdef")
    name_long = build_sandbox_name(long_id, 1)
    name_r1 = build_sandbox_name(RunId("r1"), 1)
    name_r1_2 = build_sandbox_name(RunId("r1-2"), 1)
    assert name_long != name_r1
    assert name_r1[:16] != name_r1_2[:16]

    ls_payload = json.dumps([{"name": name_long}, {"name": name_r1}, {"name": name_r1_2}]).encode(
        "utf-8"
    )
    runner = _FakeRunner(
        [
            subprocess.CompletedProcess([], 0, ls_payload, b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"[]", b""),
            subprocess.CompletedProcess([], 0, ls_payload, b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"[]", b""),
        ]
    )
    provider = SbxSandboxProvider(runner=runner)
    assert provider.reap(RunId("r1")) == [name_r1]
    assert provider.reap(long_id) == [name_long]


def test_self_test_fails_when_egress_probe_fails(tmp_path: Path) -> None:
    import io

    good_settings = json.dumps(
        {
            "browser.enabled": False,
            "sandbox.fuse": False,
            "skills.defaultMode": "off",
            "ssh.agentForwardingEnabled": False,
            "model.server.enabled": False,
            "telemetry.disabled": True,
        }
    ).encode("utf-8")
    good_policy = json.dumps(
        {
            "rules": [
                {
                    "id": "default-deny-all",
                    "scope": "global",
                    "status": "active",
                    "resource_type": "network",
                    "decision": "deny",
                    "resources": ["**"],
                }
            ]
        }
    ).encode("utf-8")

    class _Proc:
        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"AssertionError: egress open: https://example.com/\n")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 1

        def kill(self) -> None:
            pass

    class _ProbeFailRunner(_FakeRunner):
        def run(
            self,
            args: list[str],
            *,
            stdin_bytes: bytes | None = None,
            timeout_s: float = 60.0,
        ) -> subprocess.CompletedProcess[bytes]:
            del stdin_bytes, timeout_s
            self.calls.append(args)
            if args[:2] == ["daemon", "status"]:
                return subprocess.CompletedProcess(
                    args, 0, b"  Status:  \xe2\x97\x8f running\n", b""
                )
            if args[:2] == ["settings", "ls"]:
                return subprocess.CompletedProcess(args, 0, good_settings, b"")
            if args[:2] == ["policy", "ls"]:
                return subprocess.CompletedProcess(args, 0, good_policy, b"")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            return _Proc()  # type: ignore[return-value]

    provider = SbxSandboxProvider(runner=_ProbeFailRunner([]), state_dir=tmp_path)
    report = provider.self_test()
    assert report.ok is False
    assert report.checks[-1].name == "sbx_isolation_probe"
    assert report.checks[-1].ok is False


def test_doctor_rejects_not_running_status(tmp_path: Path) -> None:
    def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[2:4] == ["daemon", "status"]:
            return subprocess.CompletedProcess(argv, 0, "Status: not running\n", "")
        return subprocess.CompletedProcess(argv, 1, "", "fail")

    report = check_sandbox_health(
        run=_run, state_dir=tmp_path, disk_gb_fn=lambda _: 40.0, ram_gb_fn=lambda: 5.0
    )
    assert report.checks[0].name == "sbx_daemon"
    assert report.checks[0].ok is False


def test_create_rejects_unsupported_disk_gb() -> None:
    provider = SbxSandboxProvider(runner=_FakeRunner([]))
    with pytest.raises(ValueError, match="disk_gb"):
        provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r1"), "box", disk_gb=50))


def test_ark_doctor_cli_exit_codes_and_remediation(capsys: pytest.CaptureFixture[str]) -> None:
    from ark.cli import run_doctor
    from ark.domain.values import CheckOutcome, HealthReport

    ok_rc = run_doctor(HealthReport((CheckOutcome("sbx_daemon", True, "running"),)))
    assert ok_rc == 0
    assert "[OK] sbx_daemon: running" in capsys.readouterr().out

    fail_rc = run_doctor(HealthReport((CheckOutcome("sbx_daemon", False, "not running"),)))
    out = capsys.readouterr().out
    assert fail_rc != 0
    assert "[FAIL] sbx_daemon: not running" in out
    assert "Fix:" in out


def test_all_root_helpers_use_root_cwd_and_isolated_python() -> None:
    import io

    from ark.domain.values import ExportLimits

    popen_calls: list[list[str]] = []

    class _Proc:
        def __init__(self, out: bytes = b"") -> None:
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(out)
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

        def kill(self) -> None:
            pass

    class _InspectRunner(_FakeRunner):
        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del stdin_pipe
            popen_calls.append(args)
            if "/usr/bin/python3" in args:
                return _Proc(b"[]")  # type: ignore[return-value]
            return _Proc()  # type: ignore[return-value]

    runner = _InspectRunner(
        [
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
        ]
    )
    provider = SbxSandboxProvider(runner=runner)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r1"), "box"))
    sbx.exec(Command(("true",)))
    sbx.get(["**"], ExportLimits())

    all_execs = [c for c in [*runner.calls, *popen_calls] if c and c[0] == "exec"]
    assert all_execs
    for call in all_execs:
        assert "-w" in call and call[call.index("-w") + 1] == "/", f"missing -w /: {call}"
        if "/usr/bin/python3" in call:
            idx = call.index("/usr/bin/python3")
            assert call[idx + 1 : idx + 3] == ["-I", "-S"], f"missing -I -S: {call}"


def test_cleanup_failure_returns_infrastructure_error() -> None:
    import io

    from ark.adapters.docker_sandbox.provider import SbxSandbox

    class _Proc:
        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

        def kill(self) -> None:
            pass

    class _CleanupFailRunner(_FakeRunner):
        def run(
            self,
            args: list[str],
            *,
            stdin_bytes: bytes | None = None,
            timeout_s: float = 60.0,
        ) -> subprocess.CompletedProcess[bytes]:
            del stdin_bytes, timeout_s
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 1, b"", b"cleanup failed")

        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            return _Proc()  # type: ignore[return-value]

    provider = SbxSandboxProvider(runner=_CleanupFailRunner([]))
    res = SbxSandbox("ark-r1-1", provider, provider.runner).exec(Command(("true",)))
    assert isinstance(res, InfrastructureError)


def test_exec_timeout_drops_preserve_status_and_handles_124(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from ark.adapters.docker_sandbox.provider import SbxSandbox
    from ark.domain.values import LimitHit

    recorded: list[list[str]] = []
    times = iter([0.0, 2.5])
    monkeypatch.setattr("ark.adapters.docker_sandbox.provider.time.monotonic", lambda: next(times))

    class _Proc:
        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 124

        def kill(self) -> None:
            pass

    class _Runner(_FakeRunner):
        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del stdin_pipe
            recorded.append(args)
            return _Proc()  # type: ignore[return-value]

    provider = SbxSandboxProvider(runner=_Runner([]))
    res = SbxSandbox("ark-r1-1", provider, provider.runner).exec(
        Command(("sleep", "5"), timeout_s=2)
    )
    assert "--preserve-status" not in " ".join(recorded[0])
    assert isinstance(res, LimitHit) and res.limit == "time"


def test_exec_measures_elapsed_before_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from ark.domain.values import Exited

    # Clock: started=0.0, before cleanup=0.1 (quick exit 124), after cleanup=5.0.
    # If elapsed were measured after cleanup, a 2s timeout would misreport LimitHit.
    times = iter([0.0, 0.1, 5.0])
    monkeypatch.setattr("ark.adapters.docker_sandbox.provider.time.monotonic", lambda: next(times))

    class _Proc:
        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 124

        def kill(self) -> None:
            pass

    class _Runner(_FakeRunner):
        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            return _Proc()  # type: ignore[return-value]

    provider = SbxSandboxProvider(runner=_Runner([]))
    res = SbxSandbox("ark-r1-1", provider, provider.runner).exec(
        Command(("sh", "-c", "exit 124"), timeout_s=2)
    )
    assert isinstance(res, Exited) and res.code == 124


def test_resolve_host_executable_ignores_cwd_and_relative_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sys

    from ark.cli.bootstrap import resolve_host_executable

    cwd_dir = tmp_path / "cwd"
    rel_dir = tmp_path / "rel"
    real_dir = tmp_path / "real_bin"
    for d in (cwd_dir, rel_dir, real_dir):
        d.mkdir()

    exe_name = "sbx.exe" if sys.platform == "win32" else "sbx"
    for d in (cwd_dir, rel_dir, real_dir):
        p = d / exe_name
        p.write_text("stub", encoding="utf-8")
        if sys.platform != "win32":
            p.chmod(0o755)

    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.chdir(cwd_dir)
    monkeypatch.setenv("PATH", f".{os.pathsep}rel{os.pathsep}{real_dir}")
    if sys.platform == "win32":
        monkeypatch.setenv("PATHEXT", ".EXE")

    assert resolve_host_executable("sbx") == real_dir / exe_name
    with pytest.raises(ValueError, match="sbx_path"):
        SbxSandboxProvider()
    with pytest.raises(ValueError, match="sbx_path"):
        check_sandbox_health()


def test_get_tar_timeout_kills_process_and_raises_clear_error() -> None:
    import io

    from ark.domain.values import ExportLimits

    killed = [False]

    class _InvProc:
        def __init__(self) -> None:
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b'["a.txt"]')
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    class _HungTarProc:
        def __init__(self) -> None:
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout: float | None = None) -> int:
            if not killed[0]:
                raise subprocess.TimeoutExpired(["tar"], timeout or 1.0)
            return -9

        def kill(self) -> None:
            killed[0] = True

    class _HangTarRunner(_FakeRunner):
        def __init__(self) -> None:
            super().__init__([])
            self.count = 0

        def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
            del args, stdin_pipe
            self.count += 1
            if self.count == 1:
                return _InvProc()  # type: ignore[return-value]
            return _HungTarProc()  # type: ignore[return-value]

    provider = SbxSandboxProvider(runner=_HangTarRunner())
    sbx = SbxSandbox("ark-r1-1", provider, provider.runner)
    with pytest.raises(RuntimeError, match="timed out"):
        sbx.get(["**"], ExportLimits())
    assert killed[0] is True


def test_set_network_rejects_unexpected_policy_ls_and_clears_on_partial_failure() -> None:
    from ark.adapters.docker_sandbox.provider import SbxSandbox
    from ark.domain.values import Offline

    # 1. Unexpected policy ls shape raises RuntimeError
    bad_runner = _FakeRunner([subprocess.CompletedProcess([], 0, b'{"unexpected": 1}', b"")])
    p1 = SbxSandboxProvider(runner=bad_runner)
    with pytest.raises(RuntimeError, match="unexpected"):
        SbxSandbox("ark-r1-1", p1, bad_runner).set_network(Offline())

    # 2. Partial failure on 2nd domain clears the 1st domain before raising
    rule_a = json.dumps(
        {
            "rules": [
                {
                    "id": "r-a",
                    "sandbox_id": "ark-r1-1",
                    "resource_type": "network",
                    "decision": "allow",
                    "status": "active",
                }
            ]
        }
    ).encode("utf-8")
    partial_runner = _FakeRunner(
        [
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),
            subprocess.CompletedProcess([], 0, b"", b""),  # allow a.org ok
            subprocess.CompletedProcess([], 1, b"", b"boom"),  # allow b.org fails
            subprocess.CompletedProcess([], 0, rule_a, b""),  # cleanup ls
            subprocess.CompletedProcess([], 0, b"", b""),  # cleanup rm r-a
            subprocess.CompletedProcess([], 0, b'{"rules": []}', b""),  # cleanup verify ls
        ]
    )
    p2 = SbxSandboxProvider(runner=partial_runner)
    with pytest.raises(RuntimeError, match="failed to allow"):
        SbxSandbox("ark-r1-1", p2, partial_runner).set_network(
            AllowDomains(frozenset({"a.org", "b.org"}))
        )
    assert any(c[:3] == ["policy", "rm", "network"] for c in partial_runner.calls)


def test_destroy_wraps_sbx_ls_timeout_in_runtime_error() -> None:
    class _LsTimeoutRunner(_FakeRunner):
        def run(
            self,
            args: list[str],
            *,
            stdin_bytes: bytes | None = None,
            timeout_s: float = 60.0,
        ) -> subprocess.CompletedProcess[bytes]:
            del stdin_bytes
            self.calls.append(args)
            if args[:2] == ["ls", "--json"]:
                raise subprocess.TimeoutExpired(args, timeout_s)
            return subprocess.CompletedProcess(args, 0, b"", b"")

    provider = SbxSandboxProvider(runner=_LsTimeoutRunner([]), destroy_timeout_s=0.0)
    with pytest.raises(RuntimeError, match="sbx ls"):
        provider.destroy_sandbox("ark-r1-1")
