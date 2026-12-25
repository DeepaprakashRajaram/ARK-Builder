"""Real `sbx` sandbox test for the B4 TypeScript pack: the template passes, broken variants fail.

Uses `verify_commit` exactly as the build does: Node from the hash-pinned wheel,
TypeScript, Biome and @types/node from the integrity-locked npm tarballs,
everything offline. Excluded from the default `tools/check.py` suite; run with
`-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.verifier import VerificationVerdict, verify_commit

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


def verify(
    provider: SbxSandboxProvider,
    files: dict[str, bytes],
    expected_tests: list[str] | None = None,
) -> VerificationVerdict:
    return verify_commit(
        pack=PACK,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=files,
        run_id=RunId("ts-pack-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected_tests,
        timeout_s=180,
    )


def failed(verdict: VerificationVerdict) -> set[str]:
    return {s.stage for s in verdict.stages if s.status == "failed"}


SMOKE = ["tests.smoke.test.ts::smoke_hello"]
INDEX = "src/app/index.ts"


def test_the_template_passes_and_each_broken_variant_fails(provider: SbxSandboxProvider) -> None:
    template = dict(materialize_template(PACK))
    good = verify(provider, template, SMOKE)
    assert good.overall == "passed", [(s.stage, s.summary) for s in good.stages]

    type_error = b"export function hello(): string {\n  return 1;\n}\n"
    assert "type_check" in failed(verify(provider, {**template, INDEX: type_error}))

    lint_error = b'export function hello(): string {\n  debugger;\n  return "ok";\n}\n'
    assert "lint" in failed(verify(provider, {**template, INDEX: lint_error}))

    wrong = b'export function hello(): string {\n  return "no";\n}\n'
    assert "test" in failed(verify(provider, {**template, INDEX: wrong}, SMOKE))

    # erasableSyntaxOnly: Node cannot strip an enum, so the build refuses it.
    enum = b'export enum Mode { A }\nexport function hello(): string {\n  return "ok";\n}\n'
    assert verify(provider, {**template, INDEX: enum}).overall == "failed"
