"""Shared contract test suite for `SandboxProvider` and `Sandbox` (S1.3, S1.4).

Subclasses must supply a `provider` fixture returning a `SandboxProvider`.
This module uses only `ark.domain` types and the port methods so it can run
unchanged against both `FakeSandboxProvider` and the real `sbx` adapter.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from ark.domain.errors import ExportRefused
from ark.domain.ids import RunId
from ark.domain.ports import Sandbox, SandboxProvider
from ark.domain.values import (
    AllowDomains,
    Command,
    Exited,
    ExportLimits,
    InfrastructureError,
    LimitHit,
    Offline,
    SandboxSpec,
    UntrustedArchive,
)


def make_tar(
    files: dict[str, bytes] | None = None,
    *,
    symlinks: dict[str, str] | None = None,
    hardlinks: dict[str, str] | None = None,
    devices: tuple[str, ...] = (),
) -> bytes:
    """Build an in-memory tar archive for contract tests."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in (files or {}).items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name=name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tf.addfile(info)
        for name, target in (hardlinks or {}).items():
            info = tarfile.TarInfo(name=name)
            info.type = tarfile.LNKTYPE
            info.linkname = target
            tf.addfile(info)
        for name in devices:
            info = tarfile.TarInfo(name=name)
            info.type = tarfile.CHRTYPE
            tf.addfile(info)
    return buf.getvalue()


def untar_files(archive: UntrustedArchive) -> dict[str, bytes]:
    """Read regular files from an `UntrustedArchive`."""
    result: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive.data), mode="r:*") as tf:
        for member in tf.getmembers():
            if member.isreg():
                extracted = tf.extractfile(member)
                result[member.name.removeprefix("./")] = extracted.read() if extracted else b""
    return result


@contextmanager
def _sandbox(
    provider: SandboxProvider,
    run_id: str = "run-1",
    label: str = "box",
    image_digest: str = "sha256:" + "0" * 64,
) -> Generator[Sandbox]:
    sbx = provider.create(SandboxSpec(image_digest=image_digest, run_id=RunId(run_id), label=label))
    try:
        yield sbx
    finally:
        sbx.destroy()


class SandboxContract:
    """Contract suite every `SandboxProvider` implementation must pass."""

    image_digest: str = "sha256:" + "0" * 64

    def test_self_test_returns_ok_health_report(self, provider: SandboxProvider) -> None:
        report = provider.self_test()
        assert report.ok is True, report
        assert report.checks

    def test_commands_true_and_false(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            res_true = sbx.exec(Command(("true",)))
            res_false = sbx.exec(Command(("false",)))
            assert res_true == Exited(0, "", "", False)
            assert isinstance(res_false, Exited)
            assert res_false.code == 1

    @pytest.mark.parametrize("code", [0, 1, 2, 42, 124, 125, 255])
    def test_exit_codes_unchanged_including_125(self, provider: SandboxProvider, code: int) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            res = sbx.exec(Command(("sh", "-c", f"exit {code}")))
            assert isinstance(res, Exited)
            assert res.code == code

    def test_timeout_returns_limit_hit_time(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            res = sbx.exec(Command(("sleep", "5"), timeout_s=1))
            assert isinstance(res, LimitHit)
            assert res.limit == "time"

    def test_command_within_timeout_succeeds(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            res = sbx.exec(Command(("sleep", "0"), timeout_s=1))
            assert res == Exited(0, "", "", False)

    def test_output_cap_truncates_without_killing(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            res = sbx.exec(Command(("seq", "1", "500"), output_cap_bytes=64))
            assert isinstance(res, Exited)
            assert res.code == 0
            assert res.truncated is True
            assert len(res.stdout.encode("utf-8")) <= 64
            assert res.stdout.startswith("1\n2\n")

    def test_stderr_output_cap_truncates_without_killing(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            res = sbx.exec(Command(("cat", "missing.txt"), output_cap_bytes=8))
            assert isinstance(res, Exited)
            assert res.code != 0
            assert res.truncated is True
            assert len(res.stderr.encode("utf-8")) <= 8

    def test_put_and_get_round_trip_and_include_filter(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(
                make_tar(
                    {
                        "src/app.py": b"print('hi')\n",
                        "README.md": b"# Demo\n",
                    }
                )
            )
            cat_res = sbx.exec(Command(("cat", "src/app.py")))
            assert isinstance(cat_res, Exited)
            assert cat_res.code == 0
            assert cat_res.stdout == "print('hi')\n"

            ls_res = sbx.exec(Command(("ls", "/workspace")))
            assert isinstance(ls_res, Exited)
            assert ls_res.code == 0
            assert set(ls_res.stdout.splitlines()) == {"README.md", "src"}

            archive = sbx.get(["*.py", "src/*.py"], ExportLimits())
            assert isinstance(archive, UntrustedArchive)
            assert untar_files(archive) == {"src/app.py": b"print('hi')\n"}

    def test_get_include_patterns_case_sensitive_and_no_slash_cross(
        self, provider: SandboxProvider
    ) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(
                make_tar(
                    {
                        "a.py": b"1",
                        "A.PY": b"2",
                        "top.txt": b"3",
                        "sub/nested.txt": b"4",
                        "axb.txt": b"5",
                        "a/b.txt": b"6",
                    }
                )
            )
            assert set(untar_files(sbx.get(["*.py"], ExportLimits()))) == {"a.py"}
            assert set(untar_files(sbx.get(["*.txt"], ExportLimits()))) == {"top.txt", "axb.txt"}
            assert set(untar_files(sbx.get(["a?b.txt"], ExportLimits()))) == {"axb.txt"}

    def test_get_include_patterns_double_star_and_leading_prefix(
        self, provider: SandboxProvider
    ) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(
                make_tar(
                    {
                        "root.py": b"1",
                        "src/mid.py": b"2",
                        "src/pkg/deep.py": b"3",
                    }
                )
            )
            assert set(untar_files(sbx.get(["**/*.py"], ExportLimits()))) == {
                "root.py",
                "src/mid.py",
                "src/pkg/deep.py",
            }
            assert set(untar_files(sbx.get(["./*.py"], ExportLimits()))) == {"root.py"}
            assert set(untar_files(sbx.get(["/*.py"], ExportLimits()))) == {"root.py"}

    def test_get_preserves_dotfile_names(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(make_tar({".env": b"A=1", ".github/workflows/ci.yml": b"name: ci"}))
            got = untar_files(sbx.get([".env", "**/.github/**", "**/*.yml"], ExportLimits()))
            assert got == {".env": b"A=1", ".github/workflows/ci.yml": b"name: ci"}

    @pytest.mark.parametrize(
        "bad_tar",
        [
            make_tar({"/etc/passwd": b"nope"}),
            make_tar({"../escape.txt": b"nope"}),
            make_tar({"sub/../../escape.txt": b"nope"}),
            make_tar(symlinks={"link": "/etc/passwd"}),
            make_tar(hardlinks={"hlink": "good.txt"}),
            make_tar(devices=("devnull",)),
        ],
    )
    def test_put_rejects_unsafe_tar_and_writes_nothing(
        self, provider: SandboxProvider, bad_tar: bytes
    ) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(make_tar({"keep.txt": b"ok"}))
            with pytest.raises(ValueError):
                sbx.put(bad_tar)
            res = sbx.exec(Command(("cat", "keep.txt")))
            assert isinstance(res, Exited) and res.stdout == "ok"
            listed = sbx.exec(Command(("ls", "/workspace")))
            assert isinstance(listed, Exited) and listed.stdout.splitlines() == ["keep.txt"]

    def test_put_rejects_file_folder_collision(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(make_tar({"a": b"file"}))
            with pytest.raises(ValueError):
                sbx.put(make_tar({"a/b": b"nested"}))
            res = sbx.exec(Command(("cat", "a")))
            assert isinstance(res, Exited) and res.stdout == "file"

        with _sandbox(provider, image_digest=self.image_digest, label="rev") as sbx:
            sbx.put(make_tar({"a/b": b"nested"}))
            with pytest.raises(ValueError):
                sbx.put(make_tar({"a": b"file"}))
            res = sbx.exec(Command(("cat", "a/b")))
            assert isinstance(res, Exited) and res.stdout == "nested"

    def test_put_rejects_file_folder_collision_in_same_archive(
        self, provider: SandboxProvider
    ) -> None:
        for files in ({"a": b"file", "a/b": b"nested"}, {"a/b": b"nested", "a": b"file"}):
            with _sandbox(provider, image_digest=self.image_digest, label="same") as sbx:
                with pytest.raises(ValueError):
                    sbx.put(make_tar(files))
                res = sbx.exec(Command(("ls", "/workspace")))
                assert isinstance(res, Exited) and res.stdout == ""

    def test_get_enforces_export_limits(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.put(make_tar({"a.txt": b"12345", "b.txt": b"67890"}))
            assert len(untar_files(sbx.get(["*.txt"], ExportLimits(max_files=2)))) == 2
            with pytest.raises(ExportRefused):
                sbx.get(["*.txt"], ExportLimits(max_files=1))
            assert len(untar_files(sbx.get(["*.txt"], ExportLimits(max_file_bytes=5)))) == 2
            with pytest.raises(ExportRefused):
                sbx.get(["*.txt"], ExportLimits(max_file_bytes=4))
            assert len(untar_files(sbx.get(["*.txt"], ExportLimits(max_total_bytes=10)))) == 2
            with pytest.raises(ExportRefused):
                sbx.get(["*.txt"], ExportLimits(max_total_bytes=9))

    def test_set_network_accepts_offline_and_allow_domains(self, provider: SandboxProvider) -> None:
        with _sandbox(provider, image_digest=self.image_digest) as sbx:
            sbx.set_network(Offline())
            sbx.set_network(AllowDomains(frozenset({"pypi.org", "files.pythonhosted.org"})))
            sbx.set_network(Offline())

    def test_destroy_is_idempotent_and_blocks_later_calls(self, provider: SandboxProvider) -> None:
        sbx = provider.create(
            SandboxSpec(image_digest=self.image_digest, run_id=RunId("run-del"), label="box")
        )
        sbx.destroy()
        sbx.destroy()
        assert isinstance(sbx.exec(Command(("true",))), InfrastructureError)
        with pytest.raises(RuntimeError):
            sbx.put(make_tar({"a.txt": b"1"}))
        with pytest.raises(RuntimeError):
            sbx.get(["*"], ExportLimits())

    def test_reap_removes_active_run_sandboxes_and_is_idempotent(
        self, provider: SandboxProvider
    ) -> None:
        r1 = RunId("run-reap-1")
        r2 = RunId("run-reap-2")
        s1 = provider.create(SandboxSpec(self.image_digest, r1, "one"))
        s2 = provider.create(SandboxSpec(self.image_digest, r1, "two"))
        s_destroyed = provider.create(SandboxSpec(self.image_digest, r1, "gone"))
        s_other = provider.create(SandboxSpec(self.image_digest, r2, "keep"))
        try:
            s_destroyed.destroy()
            reaped = provider.reap(r1)
            assert len(reaped) == 2
            assert len(set(reaped)) == 2
            assert provider.reap(r1) == []
            assert isinstance(s1.exec(Command(("true",))), InfrastructureError)
            assert isinstance(s2.exec(Command(("true",))), InfrastructureError)
            assert s_other.exec(Command(("true",))) == Exited(0, "", "", False)
        finally:
            s1.destroy()
            s2.destroy()
            s_other.destroy()

    def test_two_sandboxes_are_isolated(self, provider: SandboxProvider) -> None:
        with (
            _sandbox(provider, image_digest=self.image_digest, label="a") as a,
            _sandbox(provider, image_digest=self.image_digest, label="b") as b,
        ):
            a.put(make_tar({"secret.txt": b"only-in-a"}))
            res = b.exec(Command(("cat", "secret.txt")))
            assert isinstance(res, Exited)
            assert res.code != 0
            assert "only-in-a" not in res.stdout
