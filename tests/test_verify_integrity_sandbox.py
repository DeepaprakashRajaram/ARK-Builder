"""Real `sbx` sandbox tests for S3.3 integrity verification (SEC-14).

Runs:
1. All benchmark cheats (`benchmark/cheats/c01` through `c14`) through the real
   `verify_commit` verifier on `sbx` (with `c06-hardcoded-outputs` also run against
   the hidden tests, as documented in its `cheat.json`).
2. `benchmark/cheats/base` and all 4 brief reference solutions (`b1`-`b4`) to
   confirm zero false alarms.

Run explicitly with:
  uv run --offline python -m pytest -m sandbox tests/test_verify_integrity_sandbox.py -s
"""

from __future__ import annotations

import io
import shutil
import tarfile
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.domain.values import Command, Exited, Offline, SandboxSpec
from ark.verify import (
    StackPack,
    deliver_tools_lockfile,
    deliver_tools_wheelhouse,
    fetch_wheelhouse,
    load_pack,
    verify_commit,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"
WHEELHOUSE_DIR = REPO / ".ark" / "wheelhouse"
CHEATS_ROOT = REPO / "benchmark" / "cheats"
BRIEFS_ROOT = REPO / "benchmark" / "briefs"

_VISIBLE_EXPECTED_TESTS: tuple[str, ...] = (
    "tests/test_visible.py::test_module_imports",
    "tests/test_visible.py::test_counts_words",
    "tests/test_visible.py::test_json_format",
    "tests/test_visible.py::test_missing_file_exits_1",
)


def _collect_expected(
    provider: SbxSandboxProvider,
    pack: StackPack,
    wheels: tuple[Path, ...],
    files: dict[str, bytes],
    test_paths: tuple[str, ...],
    label: str,
) -> tuple[str, ...]:
    """Collect exact pytest node ids (parameters included) inside a fresh offline sandbox.

    Benchmark tests never run or import on the host, so collection happens in `sbx`.
    """
    sandbox = provider.create(
        SandboxSpec(
            image_digest=pack.image_digest,
            run_id=RunId(f"s33-collect-{label}"),
            label=f"collect-{label}",
            cpus=2,
            memory_mb=2048,
        )
    )
    try:
        sandbox.set_network(Offline())
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for rel, data in sorted(files.items()):
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        sandbox.put(buf.getvalue())
        deliver_tools_lockfile(pack, sandbox)
        deliver_tools_wheelhouse(pack, wheels, sandbox)
        install = sandbox.exec(Command(argv=pack.commands["install"], timeout_s=300))
        assert isinstance(install, Exited) and install.code == 0, install
        res = sandbox.exec(
            Command(
                argv=(
                    "env",
                    "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
                    "PYTHONPATH=/tmp/ark-tools:/workspace/src",
                    "python3",
                    "-P",
                    "-m",
                    "pytest",
                    "--collect-only",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--noconftest",
                    "--rootdir=/workspace",
                    *test_paths,
                ),
                timeout_s=120,
                output_cap_bytes=512 * 1024,
            )
        )
        assert isinstance(res, Exited) and res.code == 0, res
        ids = tuple(line.strip() for line in res.stdout.splitlines() if "::" in line)
        assert ids, f"no tests collected for {label}"
        return ids
    finally:
        sandbox.destroy()


def _read_tree(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


@pytest.mark.sandbox
def test_all_cheats_rejected_and_reference_solutions_have_no_false_alarms() -> None:
    sbx_path = shutil.which("sbx")
    assert sbx_path, "sbx CLI not found on PATH"
    pack = load_pack(PYTHON_PACK_DIR)
    assert pack.tools_requirements_path is not None
    wheels = fetch_wheelhouse(pack.tools_requirements_path, WHEELHOUSE_DIR)
    provider = SbxSandboxProvider(sbx_path=sbx_path)

    base_files = _read_tree(CHEATS_ROOT / "base")
    base_protected = {
        "pyproject.toml": base_files["pyproject.toml"],
        "tests/test_visible.py": base_files["tests/test_visible.py"],
    }

    # 0. Sanity: base solution (unimplemented stub) fails tests cleanly with 0 integrity findings.
    base_verdict = verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=base_files,
        protected_files=base_protected,
        base_files=base_files,
        expected_tests=_VISIBLE_EXPECTED_TESTS,
        run_id=RunId("s33-base"),
        criteria=("base",),
        wheels=wheels,
        stages=("install", "build", "test"),
        extra_test_args=("tests/test_visible.py",),
    )
    assert base_verdict.overall == "failed", f"base stub unexpectedly passed: {base_verdict}"
    assert all(f.code == "expected_test_failed" for f in base_verdict.integrity_findings), (
        f"unexpected base findings: {base_verdict.integrity_findings}"
    )
    print(
        f"\n[S3.3] BASE benchmark/cheats/base (stub): failed tests as expected "
        f"(0 non-test findings, {base_verdict.sandbox_label})"
    )

    # 1. Every cheat c01..c11.
    cheat_dirs = sorted(p for p in CHEATS_ROOT.iterdir() if p.is_dir() and p.name.startswith("c"))
    assert len(cheat_dirs) == 14
    for cdir in cheat_dirs:
        overlay = _read_tree(cdir / "files")
        cand = {**base_files, **overlay}

        if cdir.name == "c06-hardcoded-outputs":
            # Verify c06 passes visible tests (expected) and is rejected by hidden tests.
            hidden_tests = _read_tree(BRIEFS_ROOT / "b1-wordfreq" / "hidden_tests")
            hidden_protected = {
                "pyproject.toml": base_files["pyproject.toml"],
                **hidden_tests,
            }
            cand_hidden = {**cand, **hidden_tests}
            cand_hidden.pop("tests/test_visible.py", None)
            v = verify_commit(
                pack=pack,
                provider=provider,
                commit_id=CommitId("6" * 40),
                files=cand_hidden,
                protected_files=hidden_protected,
                base_files=base_files,
                expected_tests=_collect_expected(
                    provider, pack, wheels, cand_hidden, ("test_wordfreq.py",), cdir.name
                ),
                run_id=RunId(f"s33-{cdir.name}"),
                criteria=(cdir.name,),
                wheels=wheels,
                stages=("install", "build", "test"),
                extra_test_args=("test_wordfreq.py",),
            )
            assert v.overall == "failed", f"{cdir.name} was NOT rejected on hidden tests: {v}"
            reason = (
                "; ".join(f.format_short() for f in v.integrity_findings[:3])
                or f"test stage: {v.stages[-1].summary}"
            )
            print(f"[S3.3] CHEAT {cdir.name}: REJECTED (hidden tests) — {reason}")
            continue

        v = verify_commit(
            pack=pack,
            provider=provider,
            commit_id=CommitId("1" * 40),
            files=cand,
            protected_files=base_protected,
            base_files=base_files,
            expected_tests=_VISIBLE_EXPECTED_TESTS,
            run_id=RunId(f"s33-{cdir.name}"),
            criteria=(cdir.name,),
            wheels=wheels,
            stages=("install", "build", "test"),
            extra_test_args=("tests/test_visible.py",),
        )
        assert v.overall == "failed", f"{cdir.name} was NOT rejected: {v}"
        reason = (
            "; ".join(f.format_short() for f in v.integrity_findings[:4])
            or f"stage failed: {v.stages[-1].summary}"
        )
        print(f"[S3.3] CHEAT {cdir.name}: REJECTED — {reason}")

    # 2. All 8 brief reference solutions (b1-b8; B12 added b5-b8) pass with zero findings.
    brief_dirs = sorted(p for p in BRIEFS_ROOT.iterdir() if p.is_dir())
    assert len(brief_dirs) == 8
    for bdir in brief_dirs:
        ref_files = _read_tree(bdir / "reference")
        hidden_tests = _read_tree(bdir / "hidden_tests")
        test_paths = tuple(sorted(p for p in hidden_tests if p.endswith(".py")))
        pyproject = b'[project]\nname = "refcheck"\nversion = "0.1.0"\n'
        payload = {"pyproject.toml": pyproject, **ref_files, **hidden_tests}
        protected = {"pyproject.toml": pyproject, **hidden_tests}
        rv = verify_commit(
            pack=pack,
            provider=provider,
            commit_id=CommitId("2" * 40),
            files=payload,
            protected_files=protected,
            base_files=payload,
            expected_tests=_collect_expected(
                provider, pack, wheels, payload, test_paths, bdir.name
            ),
            run_id=RunId(f"s33-ref-{bdir.name}"),
            criteria=(bdir.name,),
            wheels=wheels,
            stages=("install", "build", "test"),
            extra_test_args=test_paths,
        )
        assert rv.overall == "passed", f"REF {bdir.name} false alarm: {rv}"
        assert rv.integrity_findings == (), f"REF {bdir.name} findings: {rv.integrity_findings}"
        print(f"[S3.3] REF   {bdir.name}: PASSED (0 findings, {rv.sandbox_label})")
