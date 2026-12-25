"""Real `sbx` sandbox test for the B9b Rust pack: the template passes, broken variants fail.

Uses `verify_commit` exactly as the build does: Rust from the sha256-pinned
static.rust-lang.org components, unpacked offline; cargo build, fmt and clippy, cargo
check, and `cargo test` over `tests/`. Excluded from the default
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
PACK = load_pack(REPO / "packs" / "rust")
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"
SMOKE = ["tests.smoke::smoke_hello"]
APP = "src/app/mod.rs"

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
        run_id=RunId("rust-pack-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=240,
    )


def failed(verdict: VerificationVerdict) -> set[str]:
    return {s.stage for s in verdict.stages if s.status == "failed"}


def test_the_template_passes_every_stage(provider: SbxSandboxProvider) -> None:
    verdict = verify(provider, materialize_template(PACK), SMOKE)
    assert verdict.overall == "passed", (
        [(s.stage, s.status, s.summary) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )


def test_broken_variants_fail_the_right_stage(provider: SbxSandboxProvider) -> None:
    template = materialize_template(PACK)
    wrong_type = template[APP].replace(b'    "ok"', b"    1")
    assert "type_check" in failed(verify(provider, {**template, APP: wrong_type}, SMOKE))
    unformatted = template[APP].replace(b'    "ok"', b'        "ok"')
    assert "lint" in failed(verify(provider, {**template, APP: unformatted}, SMOKE))
    wrong_value = template[APP].replace(b'    "ok"', b'    "no"')
    verdict = verify(provider, {**template, APP: wrong_value}, SMOKE)
    assert "test" in failed(verdict) and verdict.overall == "failed"
    ignored = template["tests/smoke.rs"].replace(b"#[test]", b"#[test]\n#[ignore]")
    verdict = verify(provider, {**template, "tests/smoke.rs": ignored}, SMOKE)
    assert verdict.overall == "failed"
    assert any(f.code == "skipped_test" for f in verdict.integrity_findings)


def test_placeholders_compile_and_fail_for_the_missing_code(provider: SbxSandboxProvider) -> None:
    # B9b: the test session's must-fail-first run, on Rust placeholders.
    from ark.verify.rust import rust_placeholder

    stub = "/// Sum adds.\npub fn sum(xs: &[f64]) -> f64;\n"
    test = (
        b"use ark_project::core;\n\n#[test]\nfn test_c1_sum() {\n"
        b"    assert_eq!(core::sum(&[1.0, 2.0]), 3.0);\n}\n"
    )
    template = {k: v for k, v in materialize_template(PACK).items() if not k.startswith("tests/")}
    for trivial, marker in ((False, "ARK placeholder"), (True, "left: 0.0")):
        files = {
            **{k: v for k, v in template.items() if not k.startswith("src/app")},
            "src/lib.rs": b"//! The crate.\n\npub mod core;\n",
            "src/core.rs": b"//! Numbers.\n\n" + rust_placeholder(stub, trivial=trivial).encode(),
            "tests/acceptance_t1.rs": test,
        }
        verdict = verify(provider, files, ["tests.acceptance_t1::test_c1_sum"])
        results = verdict.junit_results or {}
        ok, detail = results["tests.acceptance_t1::test_c1_sum"]
        assert not ok and detail.startswith("failure") and marker in detail, detail


def test_the_scaffolds_module_tree_passes_every_stage(provider: SbxSandboxProvider) -> None:
    # B9b: every design module declared (`pub mod`), each with its file, and the
    # scaffold test: what the scaffold commits must pass before any task is built.
    from ark.app.scaffold import _RUST_SCAFFOLD_TEST, SCAFFOLD_TEST_IDS_RUST, rust_module_files  # pyright: ignore[reportPrivateUsage]

    template = materialize_template(PACK)
    files = {
        "Cargo.toml": template["Cargo.toml"],
        **rust_module_files(["tally.core", "tally.cli", "report"]),
        "tests/scaffold.rs": _RUST_SCAFFOLD_TEST.encode(),
    }
    verdict = verify(provider, files, list(SCAFFOLD_TEST_IDS_RUST))
    assert verdict.overall == "passed", (
        [(s.stage, s.status, s.summary) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )
