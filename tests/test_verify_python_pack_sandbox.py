"""Real `sbx` sandbox acceptance test for the S3.1 Python stack pack.

Runs `packs/python/pack.toml`'s exact commands verbatim:
- Fills the host hash-checked wheelhouse `.ark/wheelhouse/` first (outside timed install).
- Delivers `tools-requirements.txt` and the cached wheels outside `/workspace`.
- Proves `https://pypi.org/` succeeds and `https://registry.npmjs.org/` fails under `AllowDomains`.
- Switches to `Offline()` BEFORE `install`, and proves `https://pypi.org/` is blocked.
- Runs `install`, `build`, `lint`, `type_check`, `test` verbatim with network `Offline()`.
- Proves the exported workspace contains ONLY the template files (no tools, no wheels, no lockfile).
Excluded from the default `tools/check.py` suite; run with `-m sandbox`.
"""

from __future__ import annotations

import io
import shutil
import tarfile
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import RunId
from ark.domain.ports import Sandbox
from ark.domain.values import AllowDomains, Command, Exited, ExportLimits, Offline, SandboxSpec
from ark.verify import (
    deliver_tools_lockfile,
    deliver_tools_wheelhouse,
    fetch_wheelhouse,
    load_pack,
    materialize_template,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"
WHEELHOUSE_DIR = REPO / ".ark" / "wheelhouse"


def _build_tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _tar_names(archive: bytes) -> set[str]:
    names: set[str] = set()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tf:
        for m in tf.getmembers():
            if not m.isreg():
                continue
            rel = m.name.replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            names.add(rel.lstrip("/"))
    return names


def _url_probe(sb: Sandbox, url: str) -> Exited:
    code = f"import urllib.request; urllib.request.urlopen({url!r}, timeout=8).read(1)"
    res = sb.exec(Command(argv=("python3", "-c", code), timeout_s=20))
    assert isinstance(res, Exited), f"url probe did not exit cleanly: {res}"
    return res


@pytest.mark.sandbox
def test_python_pack_installs_from_wheelhouse_offline_in_sbx() -> None:
    sbx_path = shutil.which("sbx")
    assert sbx_path, "sbx CLI not found on PATH"

    pack = load_pack(PYTHON_PACK_DIR)
    assert pack.tools_requirements_path is not None
    template_files = materialize_template(pack)

    # 0. Populate host-side hash-checked wheelhouse first (outside timed install).
    wheels = fetch_wheelhouse(pack.tools_requirements_path, WHEELHOUSE_DIR, retries=3)
    print(f"\n[S3.1] host wheelhouse ready: {len(wheels)} verified wheels in {WHEELHOUSE_DIR}")

    provider = SbxSandboxProvider(sbx_path=sbx_path)
    sb = provider.create(
        SandboxSpec(
            image_digest=pack.image_digest,
            run_id=RunId("s31-pack-accept"),
            label="s31-pack",
            cpus=2,
            memory_mb=2048,
        )
    )
    try:
        sb.put(_build_tar(template_files))
        deliver_tools_lockfile(pack, sb)
        deliver_tools_wheelhouse(pack, wheels, sb)

        # 1. Under AllowDomains(registry_domains): pypi.org MUST succeed (positive control),
        #    and non-registry hosts MUST be blocked.
        sb.set_network(AllowDomains(frozenset(pack.registry_domains)))
        pypi_allowed = _url_probe(sb, "https://pypi.org/")
        assert pypi_allowed.code == 0, (
            f"pypi.org should be allowed under AllowDomains (exit={pypi_allowed.code}): "
            f"{pypi_allowed.stderr}"
        )
        print("[S3.1] pypi.org allowed under AllowDomains (exit=0)")
        npm_probe = _url_probe(sb, "https://registry.npmjs.org/")
        assert npm_probe.code != 0, "registry.npmjs.org should be blocked under AllowDomains"
        print(f"[S3.1] registry.npmjs.org blocked under AllowDomains (exit={npm_probe.code})")

        # 2. Switch network OFF BEFORE install, and prove pypi.org is now blocked.
        sb.set_network(Offline())
        pypi_probe = _url_probe(sb, "https://pypi.org/")
        assert pypi_probe.code != 0, "pypi.org should be blocked under Offline()"
        print(f"[S3.1] pypi.org blocked under Offline() (exit={pypi_probe.code})")

        # 3. Install 100% Offline() from local cached wheels outside /workspace.
        t0 = time.monotonic()
        install_res = sb.exec(
            Command(argv=pack.commands["install"], timeout_s=120, output_cap_bytes=64 * 1024)
        )
        elapsed_s = time.monotonic() - t0
        assert isinstance(install_res, Exited), f"install failed: {install_res}"
        assert install_res.code == 0, (
            f"install exited {install_res.code}:\n{install_res.stdout}\n{install_res.stderr}"
        )
        print(f"[S3.1] offline wheelhouse install time: {elapsed_s:.2f}s")

        # 4. Export immediately after install: workspace must contain ONLY template files.
        exported = sb.get(
            ["**"],
            ExportLimits(
                max_files=500,
                max_file_bytes=2 * 1024 * 1024,
                max_total_bytes=16 * 1024 * 1024,
            ),
        )
        assert _tar_names(exported.data) == set(template_files)
        print(f"[S3.1] post-install export clean: {sorted(_tar_names(exported.data))}")

        # 5. Run build, lint, type_check, and test verbatim with network OFF.
        for stage in ("build", "lint", "type_check", "test"):
            cmd = pack.commands[stage]
            res = sb.exec(Command(argv=cmd, timeout_s=120, output_cap_bytes=64 * 1024))
            assert isinstance(res, Exited), f"{stage} failed: {res}"
            assert res.code == 0, f"{stage} ({cmd}) exited {res.code}:\n{res.stdout}\n{res.stderr}"
            print(f"[S3.1] {stage} offline OK: {res.stdout.strip()}")

        # 6. Sanity: a broken command fails loudly.
        bad = sb.exec(Command(argv=("python3", "-m", "nonexistent_ark_check"), timeout_s=30))
        assert isinstance(bad, Exited) and bad.code != 0
    finally:
        sb.destroy()
