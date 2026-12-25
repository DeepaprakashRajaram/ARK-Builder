"""Real `sbx` sandbox test for the B9a Go pack: the template passes, broken variants fail.

Uses `verify_commit` exactly as the build does: Go from the sha256-pinned
go.dev archive, unpacked offline; build, gofmt and go vet, compile-only type
check, and `go test -json` over `tests/`. Excluded from the default
`tools/check.py` suite; run with `-m sandbox`.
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
PACK = load_pack(REPO / "packs" / "go")
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"
SMOKE = ["tests.smoke::TestSmoke_hello"]
APP = "src/app/app.go"

pytestmark = pytest.mark.sandbox


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


def verify(
    provider: SbxSandboxProvider, files: dict[str, bytes], expected: list[str]
) -> VerificationVerdict:
    return verify_commit(
        pack=PACK,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=files,
        run_id=RunId("go-pack-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=240,
    )


def failed(verdict: VerificationVerdict) -> set[str]:
    return {s.stage for s in verdict.stages if s.status == "failed"}


def test_the_template_passes_every_stage(provider: SbxSandboxProvider) -> None:
    verdict = verify(provider, materialize_template(PACK), SMOKE)
    assert verdict.overall == "passed", [
        (s.stage, s.summary, s.stdout[-800:]) for s in verdict.stages
    ]


def test_broken_variants_fail_the_right_stage(provider: SbxSandboxProvider) -> None:
    template = materialize_template(PACK)
    wrong_type = template[APP].replace(b'return "ok"', b"return 1")
    assert "type_check" in failed(verify(provider, {**template, APP: wrong_type}, SMOKE))
    unformatted = template[APP].replace(b"\treturn", b"        return")
    assert "lint" in failed(verify(provider, {**template, APP: unformatted}, SMOKE))
    wrong_value = template[APP].replace(b'return "ok"', b'return "no"')
    verdict = verify(provider, {**template, APP: wrong_value}, SMOKE)
    assert "test" in failed(verdict) and verdict.overall == "failed"
    skipped = template["tests/smoke/smoke_test.go"].replace(
        b"\tif app.Hello()", b'\tt.Skip("later")\n\tif app.Hello()'
    )
    verdict = verify(provider, {**template, "tests/smoke/smoke_test.go": skipped}, SMOKE)
    assert verdict.overall == "failed"
    assert any(f.code == "skipped_test" for f in verdict.integrity_findings)


def test_placeholders_compile_and_fail_for_the_missing_code(provider: SbxSandboxProvider) -> None:
    # B9a: the test session's must-fail-first run, on Go placeholders.
    from ark.verify.golang import go_placeholder

    stub = "package core\n\n// Sum adds.\nfunc Sum(xs []float64) float64\n"
    test = (
        b'package acceptance\n\nimport (\n\t"testing"\n\n\t"ark-project/src/tally/core"\n)\n\n'
        b"func TestC1_sum(t *testing.T) {\n\tif got := core.Sum([]float64{1, 2}); got != 3 {\n"
        b'\t\tt.Fatalf("expected 3, got %v", got)\n\t}\n}\n'
    )
    template = {k: v for k, v in materialize_template(PACK).items() if not k.startswith("tests/")}
    for trivial, marker in ((False, "ARK placeholder"), (True, "expected 3, got 0")):
        files = {
            **template,
            "src/tally/core/core.go": go_placeholder(stub, trivial=trivial).encode(),
            "tests/acceptance/t1_test.go": test,
        }
        verdict = verify(provider, files, ["tests.acceptance::TestC1_sum"])
        results = verdict.junit_results or {}
        ok, detail = results["tests.acceptance::TestC1_sum"]
        assert not ok and detail.startswith("failure") and marker in detail, detail
