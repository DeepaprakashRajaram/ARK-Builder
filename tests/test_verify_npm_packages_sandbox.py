"""Real `sbx` sandbox test for B4b: resolve a real npm package, then use it offline.

`ms` and `@types/ms` are resolved against registry.npmjs.org with npm from the
tools wheel (`--package-lock-only --ignore-scripts`), the tarballs are fetched
on the host by integrity, and `verify_commit` unpacks them into
/workspace/node_modules with no network and runs every check. Excluded from
the default `tools/check.py` suite; run with `-m sandbox`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.app.build_stage import project_wheels
from ark.app.scaffold import with_packages
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.npm_packages import resolve_npm_in_sandbox
from ark.verify.verifier import verify_commit
from ark.verify.wheelhouse import fetch_wheelhouse

REPO = Path(__file__).resolve().parents[1]
PACK = load_pack(REPO / "packs" / "typescript")
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"

pytestmark = pytest.mark.sandbox


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


def test_a_resolved_package_is_installed_offline_and_passes_every_check(
    provider: SbxSandboxProvider,
) -> None:
    assert PACK.tools_requirements_path is not None
    wheels = fetch_wheelhouse(PACK.tools_requirements_path, WHEELHOUSE)
    template = materialize_template(PACK)
    wanted = ["ms@^2.1.3", "@types/ms@^2.1.0"]
    result = resolve_npm_in_sandbox(
        PACK,
        provider,
        RunId("npm-resolve-sandbox"),
        wanted,
        manifest=template["package.json"],
        tool_wheels=wheels,
    )
    assert result.error == "", (result.error, result.output)
    assert {p.name for p in result.pins if p.direct} == {"ms", "@types/ms"}
    assert not any(p.name == "typescript" for p in result.pins)  # dev: the pack's own tools

    files = with_packages(template, "package-lock.json", result.lock_text(), wanted)
    files.pop("tests/smoke.test.ts", None)
    files["src/app/index.ts"] = (
        b'import ms from "ms";\n\n'
        b"export function hello(): string {\n"
        b"  return `hello ${ms(60000)}`;\n"
        b"}\n"
    )
    files["tests/smoke.test.ts"] = (
        b'import assert from "node:assert/strict";\n'
        b'import { test } from "node:test";\n'
        b'import { hello } from "../src/app/index.ts";\n\n'
        b'test("smoke_hello", () => {\n'
        b'  assert.equal(hello(), "hello 1m");\n'
        b"});\n"
    )
    packages = project_wheels(PACK, files, WHEELHOUSE)
    assert packages and packages[0].suffix == ".json"
    assert json.loads(files["package.json"])["dependencies"] == {
        "@types/ms": "^2.1.0",
        "ms": "^2.1.3",
    }
    verdict = verify_commit(
        pack=PACK,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=files,
        run_id=RunId("npm-install-sandbox"),
        wheels=wheels,
        protected_files=None,
        expected_tests=["tests.smoke.test.ts::smoke_hello"],
        project_wheels=packages,
        timeout_s=180,
    )
    assert verdict.overall == "passed", [(s.stage, s.status, s.summary) for s in verdict.stages]
