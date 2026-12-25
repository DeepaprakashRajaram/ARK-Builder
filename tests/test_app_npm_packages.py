"""B4b in the app: npm requests, the committed manifest and lock, exports, the pack."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.app.build import _ts_missing_detector  # pyright: ignore[reportPrivateUsage]
from ark.app.repair import GENERATED_DIRS
from ark.app.scaffold import requirement_lines, with_packages
from ark.app.vetting import chosen_packages, vetting_from_packs
from ark.domain.ids import RunId
from ark.domain.plan import Plan, PlannedPackage
from ark.domain.values import ExportLimits, SandboxSpec
from ark.verify import load_pack
from ark.verify.pack import PackError

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "packs" / "typescript" / "template" / "package.json").read_bytes()
LOCK = json.dumps(
    {
        "name": "ark-project",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "ark-project"},
            "node_modules/ms": {"version": "2.1.3"},
            "node_modules/@scope/pkg": {"version": "1.0.0"},
        },
    }
)


def test_typescript_plan_packages_become_npm_requests() -> None:
    plan = Plan((), (PlannedPackage("ms", "^2.1.3", "durations"), PlannedPackage("x", "", "y")))
    assert requirement_lines(plan, "typescript") == ["ms@^2.1.3", "x"]


def test_the_commit_gets_the_npm_lock_and_package_json_dependencies() -> None:
    named = json.loads(TEMPLATE)
    named["name"] = "tally"
    files = {"package.json": json.dumps(named).encode(), "src/a.ts": b"x"}
    out = with_packages(files, "package-lock.json", LOCK, ["ms@^2.1.3"])
    manifest = json.loads(out["package.json"])
    assert manifest["dependencies"] == {"ms": "^2.1.3"} and manifest["name"] == "tally"
    root = json.loads(out["package-lock.json"])["packages"][""]
    assert root["name"] == "tally" and root["dependencies"] == {"ms": "^2.1.3"}
    assert "requirements.lock" not in out and "pyproject.toml" not in out
    assert out["src/a.ts"] == b"x"


def test_a_missing_npm_package_is_detected_from_node_and_tsc() -> None:
    detect = _ts_missing_detector(LOCK.encode())
    node = "[ERR_MODULE_NOT_FOUND]: Cannot find package 'chalk' imported from /workspace/src/a.ts"
    tsc = "src/a.ts(1,20): error TS2307: Cannot find module '@acme/fmt/sub' or its corresponding"
    assert detect(node) == "chalk"
    assert detect(tsc) == "@acme/fmt"
    # Installed, built in or the project's own file: not a package request.
    assert detect("Cannot find package 'ms' imported from x") is None
    assert detect("Cannot find module '@scope/pkg' or its") is None
    assert detect("Cannot find module 'fs' or its") is None
    assert detect("Cannot find module './util.ts' or its") is None
    assert detect("all tests passed") is None


def test_an_installed_package_without_types_asks_for_its_types_package() -> None:
    detect = _ts_missing_detector(LOCK.encode())
    untyped = (
        "src/durs/core.ts(1,16): error TS7016: Could not find a declaration file for "
        "module 'ms'. '/workspace/node_modules/ms/index.js' implicitly has an 'any' type."
    )
    assert detect(untyped) == "@types/ms"
    scoped = "error TS7016: Could not find a declaration file for module '@acme/fmt/x'."
    assert detect(scoped) == "@types/acme__fmt"
    typed = json.loads(LOCK)
    typed["packages"]["node_modules/@types/ms"] = {"version": "2.1.0"}
    assert _ts_missing_detector(json.dumps(typed).encode())(untyped) is None


def test_node_modules_is_never_exported_or_staged() -> None:
    box = FakeSandboxProvider().create(SandboxSpec(image_digest="x", run_id=RunId("r"), label="t"))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in ("src/a.ts", "node_modules/ms/index.js", "src/node_modules/x/y.js"):
            info = tarfile.TarInfo(name)
            info.size = 1
            tf.addfile(info, io.BytesIO(b"x"))
    box.put(buf.getvalue())
    archive = box.get(("**",), ExportLimits())
    with tarfile.open(fileobj=io.BytesIO(archive.data)) as tf:
        assert tf.getnames() == ["src/a.ts"]
    assert "node_modules" in GENERATED_DIRS


def test_the_typescript_pack_resolves_with_npm_and_vets_against_npm() -> None:
    pack = load_pack(ROOT / "packs" / "typescript")
    assert pack.packages_format == "npm" and pack.packages_lockfile == "package-lock.json"
    assert pack.npm_node_bin == "/tmp/ark-tools/nodejs_wheel/bin"  # noqa: S108
    rules = vetting_from_packs(ROOT / "packs")
    assert rules["typescript"].registry == "npm" and rules["typescript"].target_python is None
    assert rules["python"].registry == "PyPI"


def test_node_builtins_are_not_npm_packages() -> None:
    from ark.domain.design import Design

    del Design
    names = ["node:fs", "fs", "chalk", "@acme/fmt"]

    class Chosen:
        packages = tuple(type("P", (), {"name": n})() for n in names)

    class D:
        def chosen(self) -> Chosen:
            return Chosen()

    assert chosen_packages(D(), "npm") == ["chalk", "@acme/fmt"]  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("table", "fragment"),
    [
        ('format = "npm"\nlockfile = "npm.lock"\nnode_bin = "/tmp/n"', "package-lock.json"),
        ('format = "npm"\nlockfile = "package-lock.json"\nnode_bin = "/workspace/n"', "outside"),
        ('format = "cargo"\nlockfile = "Cargo.lock"', "pip or npm"),
    ],
)
def test_a_bad_npm_packages_table_is_refused(tmp_path: Path, table: str, fragment: str) -> None:
    src = ROOT / "packs" / "typescript"
    dest = tmp_path / "pack"
    import shutil

    shutil.copytree(src, dest)
    text = (dest / "pack.toml").read_text(encoding="utf-8")
    start = text.index("[packages]")
    end = text.index("node_bin", start)
    end = text.index("\n", end) + 1
    (dest / "pack.toml").write_text(
        text[:start] + "[packages]\n" + table + "\n" + text[end:], encoding="utf-8"
    )
    with pytest.raises(PackError, match=fragment):
        load_pack(dest)


def test_every_design_option_must_list_its_packages() -> None:
    from ark.agent.direction import DESIGN_SCHEMA

    option = DESIGN_SCHEMA["properties"]["options"]["items"]
    assert "packages" in option["required"]
