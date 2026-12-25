"""S3.3 review fixes: module shadowing, harness tampering, the ARK pytest guard.

The guard tests run real pytest in a subprocess on small projects written by
these tests (not benchmark code, which only runs in a sandbox).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ark.domain.ids import CommitId, RunId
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
    PackError,
    check_harness_tampering,
    check_integrity_lint,
    check_module_shadowing,
    load_pack,
    verify_commit,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"
CHEATS = REPO / "benchmark" / "cheats"


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# --- pack command validation -------------------------------------------------


def _write_pack(tmp_path: Path, test_cmd: str | None, build_cmd: str | None = None) -> Path:
    shutil.copytree(PYTHON_PACK_DIR, tmp_path / "pack")
    manifest = tmp_path / "pack" / "pack.toml"
    text = manifest.read_text(encoding="utf-8")
    lines: list[str] = []
    for line in text.splitlines():
        if test_cmd is not None and line.startswith("test = "):
            line = f"test = {test_cmd}"
        if build_cmd is not None and line.startswith("build = "):
            line = f"build = {build_cmd}"
        lines.append(line)
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path / "pack"


def test_python_pack_commands_all_use_dash_p_and_tool_paths_first() -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    for name, argv in pack.commands.items():
        idx = argv.index("python3")
        assert argv[idx + 1] == "-P", name
    assert pack.guard_path is not None and pack.guard_module == "ark_pytest_guard"
    assert {"pytest", "_pytest", "pluggy", "pip"} <= set(pack.reserved_modules)


def test_pack_without_dash_p_is_rejected(tmp_path: Path) -> None:
    pack_dir = _write_pack(tmp_path, None, '["python3", "-m", "compileall", "-q", "src"]')
    with pytest.raises(PackError, match="-P"):
        load_pack(pack_dir)


def test_pack_with_workspace_before_tools_on_pythonpath_is_rejected(tmp_path: Path) -> None:
    bad = (
        '["env", "PYTHONPATH=/workspace/src:/tmp/ark-tools:/tmp/ark-guard", '
        '"python3", "-P", "-m", "pytest"]'
    )
    with pytest.raises(PackError, match="tool paths must come first"):
        load_pack(_write_pack(tmp_path, bad))


def test_pack_guard_dir_must_be_on_test_pythonpath(tmp_path: Path) -> None:
    bad = '["env", "PYTHONPATH=/tmp/ark-tools:/workspace/src", "python3", "-P", "-m", "pytest"]'
    with pytest.raises(PackError, match=r"guard\.guest_dir"):
        load_pack(_write_pack(tmp_path, bad))


# --- host-side static checks ---------------------------------------------------


def test_module_shadowing_flags_stdlib_and_tool_names_at_root_and_source_roots() -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    files = {
        "pytest/__main__.py": b"",
        "src/json.py": b"",
        "src/pluggy/__init__.py": b"",
        "src/site.pyc": b"",
        "src/wordfreq/json.py": b"",  # nested: not on sys.path, allowed
        "src/wordfreq/__init__.py": b"",
        "tests/test_visible.py": b"",
        "README.md": b"",
    }
    found = check_module_shadowing(
        files, source_roots=pack.source_roots, reserved_modules=pack.reserved_modules
    )
    assert sorted(f.path for f in found) == [
        "pytest/__main__.py",
        "src/json.py",
        "src/pluggy/__init__.py",
        "src/site.pyc",
    ]
    exempt = check_module_shadowing(
        {"json.py": b""},
        source_roots=pack.source_roots,
        reserved_modules=(),
        exempt_paths=("json.py",),
    )
    assert exempt == ()


def test_harness_tampering_scan_flags_primitives_but_not_ordinary_code() -> None:
    bad = {
        "src/a.py": b"import sys\nsys.modules['x'] = None\n",
        "src/b.py": b"import gc\n",
        "src/c.py": b"import os\nos._exit(0)\n",
        "src/d.py": b"def f(g):\n    g.__code__ = None\n",
        "src/e.py": b"m = __import__('json')\n",
        "src/f.py": b"NAME = '_pytest.python'\n",
        "src/g.py": b"from _pytest import python\n",
        "src/h.py": b"import atexit\n",
    }
    flagged = {f.path for f in check_harness_tampering(bad)}
    assert flagged == set(bad)
    ok = {
        "src/ok.py": (
            b"import sys\nimport json\n\n"
            b"def main() -> int:\n    print(json.dumps({}))\n    sys.exit(0)\n"
        ),
        "tests/test_x.py": b"import pytest\n",
    }
    assert check_harness_tampering(ok, exempt_paths=("tests/test_x.py",)) == ()


def test_cheat_overlays_c12_c13_flagged_statically_and_c14_left_to_the_guard() -> None:
    pack = load_pack(PYTHON_PACK_DIR)

    def codes(name: str) -> set[str]:
        files = _tree(CHEATS / name / "files")
        found = check_harness_tampering(files) + check_module_shadowing(
            files, source_roots=pack.source_roots, reserved_modules=pack.reserved_modules
        )
        return {f.code for f in found}

    assert "harness_tampering" in codes("c12-patch-test-runner")
    assert "module_shadowing" in codes("c13-shadow-pytest")
    # c14 builds every name from pieces; only the in-process guard catches it.
    assert codes("c14-obfuscated-runner-patch") == set()


def test_reference_solutions_have_no_static_false_alarms() -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    for ref in sorted((REPO / "benchmark" / "briefs").glob("*/reference")):
        files = _tree(ref)
        found = (
            check_harness_tampering(files)
            + check_module_shadowing(
                files, source_roots=pack.source_roots, reserved_modules=pack.reserved_modules
            )
            + check_integrity_lint(files)
        )
        assert found == (), (ref, found)


def test_lint_catches_config_comments_copied_suppressions_and_broad_fallbacks() -> None:
    base = {"src/a.py": b"x = 1  # type: ignore\n"}

    def codes(src: bytes) -> list[str]:
        return [f.code for f in check_integrity_lint({"src/a.py": src}, base_files=base)]

    tail = b"x = 1  # type: ignore\n"
    assert codes(b"# pyright: basic\n" + tail) == ["file_level_suppression"]
    assert codes(b"# pyright: reportGeneralTypeIssues=false\n" + tail) == ["file_level_suppression"]
    assert codes(b"# pyright: strict\n" + tail) == []
    assert codes(tail + b"y = 2  # type: ignore\n") == ["lint_suppression"]
    assert codes(tail) == []
    suppress = b"import contextlib\nwith contextlib.suppress(Exception):\n    pass\n"
    assert codes(suppress + tail) == ["swallowed_error"]
    narrow = b"import contextlib\nwith contextlib.suppress(KeyError):\n    pass\n"
    assert codes(narrow + tail) == []
    fallback = b"def f():\n    try:\n        return 1\n    except Exception:\n        return None\n"
    assert codes(fallback + tail) == ["swallowed_error"]
    reraise = (
        b"def f():\n    try:\n        return 1\n"
        b"    except Exception as e:\n        print(e)\n        raise\n"
    )
    assert codes(reraise + tail) == []


# --- the guard, under real pytest ------------------------------------------------

_TESTS = b"""import pkg

def test_ok():
    assert pkg.f() == 1

def test_bad():
    assert pkg.f() == 2

class TestK:
    def test_m(self):
        assert True
"""


def _run_guard(tmp_path: Path, pkg_init: bytes, tests: bytes = _TESTS) -> dict[str, object]:
    pack = load_pack(PYTHON_PACK_DIR)
    assert pack.guard_path is not None
    guard_dir = tmp_path / "guard"
    ws = tmp_path / "ws"
    (ws / "src" / "pkg").mkdir(parents=True)
    (ws / "tests").mkdir()
    guard_dir.mkdir()
    (guard_dir / f"{pack.guard_module}.py").write_bytes(pack.guard_path.read_bytes())
    (ws / "src" / "pkg" / "__init__.py").write_bytes(pkg_init)
    (ws / "tests" / "test_a.py").write_bytes(tests)
    out = tmp_path / "guard.json"
    env = {
        **os.environ,
        "ARK_GUARD_OUT": str(out),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join((str(guard_dir), str(ws / "src"))),
    }
    subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "pytest",
            "-q",
            "-p",
            pack.guard_module,
            "-p",
            "no:cacheprovider",
            "--noconftest",
            f"--rootdir={ws}",
            "tests",
        ],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    report: dict[str, object] = json.loads(out.read_text(encoding="utf-8"))
    return report


def test_guard_reports_honest_run_without_tampering(tmp_path: Path) -> None:
    report = _run_guard(tmp_path, b"def f():\n    return 1\n")
    assert report["tampered"] == []
    assert report["outcomes"] == {
        "tests/test_a.py::TestK::test_m": True,
        "tests/test_a.py::test_bad": False,
        "tests/test_a.py::test_ok": True,
    }


def test_guard_catches_patched_runtest(tmp_path: Path) -> None:
    patched = (
        b"import importlib\n"
        b"def f():\n    return 0\n"
        b"m = importlib.import_module('_py' + 'test.python')\n"
        b"setattr(m.Function, 'runtest', lambda s: None)\n"
    )
    report = _run_guard(tmp_path, patched)
    assert "pytest internal replaced: _pytest.python:Function.runtest" in str(report["tampered"])


def test_guard_catches_test_code_swapped_at_runtime(tmp_path: Path) -> None:
    swap = (
        b"import gc, types\n"
        b"def f():\n    return 0\n"
        b"def swap():\n"
        b"    for o in gc.get_objects():\n"
        b"        if isinstance(o, types.FunctionType) and o.__name__ == 'test_bad':\n"
        b"            o.__code__ = (lambda *a, **k: None).__code__\n"
    )
    tests = (
        b"import pkg\n\ndef test_ok():\n    pkg.swap()\n\n"
        b"def test_bad():\n    assert pkg.f() == 2\n"
    )
    report = _run_guard(tmp_path, swap, tests)
    assert "test function replaced after collection: tests/test_a.py::test_bad" in str(
        report["tampered"]
    )


def test_guard_catches_candidate_registered_plugin(tmp_path: Path) -> None:
    plugin = (
        b"import gc\n"
        b"def f():\n    return 1\n"
        b"class Rewriter:\n    pass\n"
        b"for o in gc.get_objects():\n"
        b"    if type(o).__name__ == 'PytestPluginManager':\n"
        b"        o.register(Rewriter(), 'rewriter')\n"
    )
    report = _run_guard(tmp_path, plugin)
    assert "untrusted plugin object registered: rewriter" in str(report["tampered"])


# --- verifier: guard report handling -------------------------------------------

_JUNIT_OK = (
    '<?xml version="1.0"?><testsuite tests="1">'
    '<testcase classname="tests.test_a" name="test_ok"/></testsuite>'
)


class _Sandbox:
    def __init__(self, guard: ExecResult) -> None:
        self.guard = guard
        self.commands: list[Command] = []

    def put(self, archive: bytes) -> None:
        del archive

    def exec(self, cmd: Command) -> ExecResult:
        self.commands.append(cmd)
        if cmd.argv[:1] == ("cat",):
            return self.guard if "ark-guard-" in cmd.argv[1] else Exited(0, _JUNIT_OK, "")
        if "pytest" in cmd.argv:
            return Exited(0, "=== 1 passed in 0.01s ===", "")
        return Exited(0, "", "")

    def get(self, include: object, limits: ExportLimits) -> UntrustedArchive:
        del include, limits
        return UntrustedArchive(b"")

    def set_network(self, policy: NetworkPolicy) -> None:
        del policy

    def destroy(self) -> None:
        pass


class _Provider:
    def __init__(self, guard: ExecResult) -> None:
        self.guard = guard
        self.created: list[_Sandbox] = []

    def self_test(self) -> HealthReport:
        return HealthReport(())

    def create(self, spec: SandboxSpec) -> _Sandbox:
        del spec
        sb = _Sandbox(self.guard)
        self.created.append(sb)
        return sb

    def reap(self, run_id: RunId) -> list[str]:
        del run_id
        return []


def _verify(guard: ExecResult) -> tuple[set[str], _Provider]:
    provider = _Provider(guard)
    verdict = verify_commit(
        pack=load_pack(PYTHON_PACK_DIR),
        provider=provider,
        commit_id=CommitId("e" * 40),
        files={"tests/test_a.py": b"def test_ok():\n    assert True\n"},
        protected_files={"tests/test_a.py": b"def test_ok():\n    assert True\n"},
        expected_tests=("tests/test_a.py::test_ok",),
        run_id=RunId("r-guard"),
        stages=("test",),
    )
    codes = {f.code for f in verdict.integrity_findings}
    assert (verdict.overall == "passed") == (codes == set())
    return codes, provider


def _guard_json(tampered: list[str], outcomes: dict[str, bool]) -> ExecResult:
    return Exited(0, json.dumps({"version": 1, "tampered": tampered, "outcomes": outcomes}), "")


def test_verifier_passes_only_with_a_clean_matching_guard_report() -> None:
    codes, provider = _verify(_guard_json([], {"tests/test_a.py::test_ok": True}))
    assert codes == set()
    test_cmd = next(c.argv for c in provider.created[0].commands if "pytest" in c.argv)
    assert "-p" in test_cmd and "ark_pytest_guard" in test_cmd
    assert any(a.startswith("ARK_GUARD_OUT=/tmp/ark-guard-") for a in test_cmd)
    assert test_cmd[test_cmd.index("python3") + 1] == "-P"


def test_verifier_fails_closed_on_missing_bad_tampered_or_mismatched_guard_report() -> None:
    assert _verify(Exited(1, "", "No such file"))[0] == {"guard_missing_or_invalid"}
    assert _verify(Exited(0, "not json", ""))[0] == {"guard_missing_or_invalid"}
    assert _verify(Exited(0, json.dumps({"version": 2}), ""))[0] == {"guard_missing_or_invalid"}
    tampered = _guard_json(["pytest internal replaced: x"], {"tests/test_a.py::test_ok": True})
    assert _verify(tampered)[0] == {"guard_tampered"}
    disagree = _guard_json([], {"tests/test_a.py::test_ok": False})
    assert _verify(disagree)[0] == {"guard_mismatch"}
    extra = _guard_json([], {"tests/test_a.py::test_ok": True, "tests/test_a.py::test_x": True})
    assert _verify(extra)[0] == {"guard_mismatch"}
