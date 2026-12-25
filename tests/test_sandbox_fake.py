"""Contract and fake-specific tests for `FakeSandboxProvider` (S1.3)."""

from __future__ import annotations

import pytest
from tests.sandbox_contract import SandboxContract, make_tar

from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.domain.ids import RunId
from ark.domain.values import (
    AllowDomains,
    Command,
    Exited,
    InfrastructureError,
    Offline,
    SandboxSpec,
)


class TestFakeSandbox(SandboxContract):
    """Run the shared contract suite against `FakeSandboxProvider`."""

    @pytest.fixture
    def provider(self) -> FakeSandboxProvider:
        return FakeSandboxProvider()


def test_fake_rejects_unsupported_commands() -> None:
    provider = FakeSandboxProvider()
    sbx = provider.create(SandboxSpec("sha256:x", RunId("r1"), "box"))
    for argv in (("echo", "hi"), ("sh", "-c", "echo hi"), ("python", "-c", "1"), ()):
        assert sbx.exec(Command(argv)) == InfrastructureError("unsupported in fake")


def test_fake_can_report_unhealthy() -> None:
    provider = FakeSandboxProvider(healthy=False)
    report = provider.self_test()
    assert report.ok is False
    provider.set_healthy(True)
    assert provider.self_test().ok is True


def test_fake_records_network_policy() -> None:
    provider = FakeSandboxProvider()
    sbx = provider.create(SandboxSpec("sha256:x", RunId("r1"), "box"))
    assert sbx.policy == Offline()
    allow = AllowDomains(frozenset({"pypi.org"}))
    sbx.set_network(allow)
    assert sbx.policy == allow


def test_fake_ls_missing_path() -> None:
    provider = FakeSandboxProvider()
    sbx = provider.create(SandboxSpec("sha256:x", RunId("r1"), "box"))
    res_ls = sbx.exec(Command(("ls", "missing_dir")))
    assert isinstance(res_ls, Exited)
    assert res_ls.code == 2


def test_fake_seq_stops_past_output_cap() -> None:
    provider = FakeSandboxProvider()
    sbx = provider.create(SandboxSpec("sha256:x", RunId("r1"), "box"))
    res = sbx.exec(Command(("seq", "1", "3000000"), output_cap_bytes=64))
    assert isinstance(res, Exited)
    assert res.code == 0
    assert res.truncated is True
    assert len(res.stdout.encode("utf-8")) <= 64


def test_fake_put_rejects_atomic_mixed_archive_and_invalid_tar() -> None:
    provider = FakeSandboxProvider()
    sbx = provider.create(SandboxSpec("sha256:x", RunId("r1"), "box"))
    bad_mixed = make_tar({"good.txt": b"1", "../bad.txt": b"2"})
    with pytest.raises(ValueError):
        sbx.put(bad_mixed)
    assert isinstance(sbx.exec(Command(("cat", "good.txt"))), Exited)
    assert sbx.exec(Command(("cat", "good.txt"))) == Exited(
        1, "", "cat: good.txt: No such file or directory\n", False
    )
    with pytest.raises(ValueError):
        sbx.put(b"not-a-tar")
