"""Parity test for `list_files` and `search` on the real `sbx` sandbox (S2.3).

Run with: `uv run --offline python -m pytest -m sandbox tests/test_agent_tools_sandbox.py`
"""

from __future__ import annotations

import io
import tarfile

import pytest

from ark.adapters.docker_sandbox import DEFAULT_SHELL_KIT, SbxSandboxProvider
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.agent.tools import SessionSignals, ToolContext, build_working_tools
from ark.cli.bootstrap import resolve_host_executable
from ark.domain.ids import RunId
from ark.domain.values import Offline, SandboxSpec

pytestmark = pytest.mark.sandbox
SBX_EXE = str(resolve_host_executable("sbx"))


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_list_files_and_search_match_between_fake_and_real_sandbox() -> None:
    files = {
        "src/app.py": b"NEEDLE = 42\n",
        "src/util.py": b"VALUE = 1\n",
        "node_modules/pkg/index.js": b"NEEDLE = 0\n",
        "build/out.txt": b"NEEDLE = 99\n",
        ".ark-output/saved.txt": b"NEEDLE = 77\n",
    }
    archive = _tar(files)

    fake = FakeSandboxProvider().create(
        SandboxSpec(DEFAULT_SHELL_KIT, RunId("s23-parity-fake"), "fake")
    )
    real = SbxSandboxProvider(sbx_path=SBX_EXE).create(
        SandboxSpec(DEFAULT_SHELL_KIT, RunId("s23-parity-real"), "real")
    )
    try:
        for sb in (fake, real):
            sb.set_network(Offline())
            sb.put(archive)

        fake_tools = {t.name: t for t in build_working_tools(ToolContext(fake, SessionSignals()))}
        real_tools = {t.name: t for t in build_working_tools(ToolContext(real, SessionSignals()))}

        assert real_tools["list_files"].call({}) == fake_tools["list_files"].call({})
        assert real_tools["search"].call({"pattern": "NEEDLE"}) == fake_tools["search"].call(
            {"pattern": "NEEDLE"}
        )
    finally:
        real.destroy()
        fake.destroy()
