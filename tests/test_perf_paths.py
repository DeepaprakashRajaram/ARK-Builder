"""The faster paths keep their protections.

ARK's wheel installer, the cached plain tars, and the batched deliveries.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from ark.domain.values import Command, Exited
from ark.verify import load_pack
from ark.verify.pack import ToolArchive
from ark.verify.toolchains import deliver_toolchains, plain_tar
from ark.verify.wheelhouse import (
    _INSTALLER,  # pyright: ignore[reportPrivateUsage]
    INSTALLER_NAME,
    deliver_tools,
)

ROOT = Path(__file__).resolve().parents[1]


def wheel(
    folder: Path, name: str, members: dict[str, bytes], executable: tuple[str, ...] = ()
) -> str:
    path = folder / name
    with zipfile.ZipFile(path, "w") as zf:
        for member, data in members.items():
            info = zipfile.ZipInfo(member)
            info.external_attr = (0o755 if member in executable else 0o644) << 16
            zf.writestr(info, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install(tmp: Path, requirements: str) -> subprocess.CompletedProcess[str]:
    (tmp / "req.txt").write_text(requirements, encoding="utf-8")
    (tmp / "install.py").write_text(_INSTALLER, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(tmp / "install.py"), str(tmp / "req.txt"),
         str(tmp / "w"), str(tmp / "t")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip


def test_the_installer_unpacks_hash_checked_wheels_as_pip_does(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    tool = wheel(
        tmp_path / "w",
        "tool-1.0-py3-none-any.whl",
        {
            "tool/__init__.py": b"x = 1\n",
            "tool-1.0.dist-info/METADATA": b"Name: tool\n",
            "tool-1.0.data/scripts/tool": b"#!/bin/sh\n",
            "tool-1.0.data/purelib/extra.py": b"y = 2\n",
            "tool-1.0.data/headers/h.h": b"",
        },
    )
    res = install(tmp_path, f"tool==1.0 \\\n    --hash=sha256:{tool}\n")
    assert res.returncode == 0, res.stderr
    target = tmp_path / "t"
    assert (target / "tool" / "__init__.py").read_bytes() == b"x = 1\n"
    assert (target / "extra.py").is_file() and (
        target / "tool-1.0.dist-info" / "METADATA"
    ).is_file()
    assert (target / "bin" / "tool").is_file() and not (target / "h.h").exists()


def test_the_installer_refuses_a_wrong_hash_or_a_missing_wheel(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    wheel(tmp_path / "w", "tool-1.0-py3-none-any.whl", {"tool/__init__.py": b""})
    wrong = install(tmp_path, "tool==1.0 --hash=sha256:" + "0" * 64 + "\n")
    assert wrong.returncode != 0 and "no wheel with a matching hash for: tool" in wrong.stderr
    assert not (tmp_path / "t" / "tool").exists()
    unpinned = install(tmp_path, "tool\n")
    assert unpinned.returncode != 0 and "==VERSION and --hash" in unpinned.stderr


def test_the_installer_keeps_every_file_inside_the_target(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    sha = wheel(tmp_path / "w", "evil-1.0-py3-none-any.whl", {"../escaped.py": b"boom"})
    res = install(tmp_path, f"evil==1.0 --hash=sha256:{sha}\n")
    assert res.returncode != 0 and "outside the target folder" in res.stderr
    assert not (tmp_path / "escaped.py").exists()


def test_the_installer_takes_the_wheel_built_for_this_python(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    other = "cp27"
    mine = f"cp{sys.version_info[0]}{sys.version_info[1]}"
    a = wheel(
        tmp_path / "w", f"fast-1.0-{other}-{other}-linux_x86_64.whl", {"fast/__init__.py": b"old"}
    )
    b = wheel(
        tmp_path / "w", f"fast-1.0-{mine}-{mine}-linux_x86_64.whl", {"fast/__init__.py": b"new"}
    )
    res = install(tmp_path, f"fast==1.0 --hash=sha256:{a} --hash=sha256:{b}\n")
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "t" / "fast" / "__init__.py").read_bytes() == b"new"


def tgz(path: Path, files: dict[str, bytes]) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    path.write_bytes(gzip.compress(buf.getvalue()))


def test_an_archive_is_decompressed_once_and_its_copy_checked_on_every_use(tmp_path: Path) -> None:
    archive = tmp_path / "go-abc.tar.gz"
    tgz(archive, {"go/bin/go": b"binary"})
    plain = plain_tar(archive)
    assert plain.name == "go-abc.tar" and (tmp_path / "go-abc.tar.sha256").is_file()
    with tarfile.open(plain) as tf:
        assert tf.getnames() == ["go/bin/go"]
    stamp = plain.stat().st_mtime_ns
    assert plain_tar(archive) == plain and plain.stat().st_mtime_ns == stamp  # reused
    plain.write_bytes(b"tampered")
    again = plain_tar(archive)
    with tarfile.open(again) as tf:
        assert tf.getnames() == ["go/bin/go"]  # made again from the checked archive
    zipped = tmp_path / "provider.zip"
    zipped.write_bytes(b"zip")
    assert plain_tar(zipped) == zipped


class Box:
    def __init__(self) -> None:
        self.puts: list[bytes] = []
        self.commands: list[tuple[str, ...]] = []

    def put(self, archive: bytes) -> None:
        self.puts.append(archive)

    def exec(self, cmd: Command) -> Exited:
        self.commands.append(cmd.argv)
        return Exited(0, "", "")


def test_every_toolchain_archive_goes_in_one_put_and_one_command(tmp_path: Path) -> None:
    parts: list[tuple[ToolArchive, Path]] = []
    for name in ("rustc", "cargo", "clippy"):
        path = tmp_path / f"{name}.tar.gz"
        tgz(path, {f"{name}/bin/{name}": b"x"})
        parts.append(
            (
                ToolArchive(
                    name,
                    f"https://static.rust-lang.org/{name}.tar.xz",
                    "a" * 64,
                    "/tmp/ark-rust",  # noqa: S108
                    2,
                ),
                path,
            )
        )
    box = Box()
    deliver_toolchains(parts, box)  # pyright: ignore[reportArgumentType]
    assert len(box.puts) == 1 and len(box.commands) == 1
    script = box.commands[0][-1]
    assert script.count('rm -rf "/tmp/ark-rust"') == 1  # the shared folder is cleared once
    assert script.count("unpack.py") == 3
    with tarfile.open(fileobj=io.BytesIO(box.puts[0])) as tf:
        names = tf.getnames()
    assert sum(n.endswith(".tar") for n in names) == 3  # plain tars, decompressed on the host
    box_empty = Box()
    deliver_toolchains([], box_empty)  # pyright: ignore[reportArgumentType]
    assert box_empty.puts == [] and box_empty.commands == []


def test_the_tools_lockfile_wheels_and_installer_go_in_one_put(tmp_path: Path) -> None:
    pack = load_pack(ROOT / "packs" / "python")
    wheel_path = tmp_path / "x-1.0-py3-none-any.whl"
    wheel_path.write_bytes(b"w")
    box = Box()
    deliver_tools(pack, (wheel_path,), box)  # pyright: ignore[reportArgumentType]
    assert len(box.puts) == 1 and len(box.commands) == 1
    with tarfile.open(fileobj=io.BytesIO(box.puts[0])) as tf:
        names = set(tf.getnames())
    assert {
        ".ark-tools-staging.tmp/requirements.txt",
        f".ark-tools-staging.tmp/wheels/{wheel_path.name}",
        f".ark-tools-staging.tmp/wheels/{INSTALLER_NAME}",
    } <= names
    script = box.commands[0][-1]
    assert (
        str(pack.tools_guest_requirements) in script and str(pack.tools_guest_wheels_dir) in script
    )


@pytest.mark.parametrize("pack_id", ["python", "typescript"])
def test_the_packs_install_their_tools_with_arks_installer(pack_id: str) -> None:
    install_cmd = load_pack(ROOT / "packs" / pack_id).commands["install"]
    # -P first, as every Python command in a pack (test_verify_harness_guard), then -I.
    assert install_cmd[:4] == ("python3", "-P", "-I", f"/tmp/ark-wheels/{INSTALLER_NAME}")  # noqa: S108
