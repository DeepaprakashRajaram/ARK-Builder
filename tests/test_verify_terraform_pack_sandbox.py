"""Real `sbx` sandbox test for the B9d Terraform pack: offline, against mocked providers.

Uses `verify_commit` exactly as the build does: OpenTofu and the AWS and random
providers from their vendors, pinned by SHA-256 and unpacked offline into a
filesystem mirror; `tofu init`, `tofu fmt`, `tofu validate` in every module
folder and the root, and `tofu test -json`. Nothing is deployed. Excluded from
the default `tools/check.py` suite; run with `-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.terraform import tofu_placeholder
from ark.verify.verifier import VerificationVerdict, verify_commit

REPO = Path(__file__).resolve().parents[1]
PACK = load_pack(REPO / "packs" / "terraform")
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"
SMOKE = ["tests.smoke::smoke_hello"]
APP = "src/app/main.tf"

pytestmark = pytest.mark.sandbox

LOGS = b"""variable "name" {
  type        = string
  description = "The bucket name's prefix."

  validation {
    condition     = length(var.name) >= 3
    error_message = "The name needs at least 3 characters."
  }
}

resource "random_id" "suffix" {
  byte_length = 4
}

resource "aws_s3_bucket" "this" {
  bucket = "${var.name}-${random_id.suffix.hex}"
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket                  = aws_s3_bucket.this.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

output "bucket_name" {
  description = "The bucket's name."
  value       = aws_s3_bucket.this.bucket
}

output "public_blocked" {
  description = "Whether public access is blocked."
  value       = aws_s3_bucket_public_access_block.this.block_public_policy
}
"""

STUB = """variable "name" {
  type        = string
  description = "The bucket name's prefix."
}

output "bucket_name" {
  description = "The bucket's name."
  value       = null
}

output "public_blocked" {
  description = "Whether public access is blocked."
  value       = null
}
"""

LOGS_TEST = b"""mock_provider "aws" {}

run "c1_bucket_uses_the_name" {
  module {
    source = "./src/logs"
  }

  variables {
    name = "ark-logs"
  }

  assert {
    condition     = startswith(output.bucket_name, "ark-logs-")
    error_message = "the bucket name starts with the prefix"
  }
}

run "c2_public_access_is_blocked" {
  module {
    source = "./src/logs"
  }

  variables {
    name = "ark-logs"
  }

  assert {
    condition     = output.public_blocked == true
    error_message = "public access is blocked"
  }
}

run "c3_a_short_name_is_refused" {
  command = plan

  module {
    source = "./src/logs"
  }

  variables {
    name = "ab"
  }

  expect_failures = [var.name]
}
"""
LOGS_IDS = [
    "tests.t1::c1_bucket_uses_the_name",
    "tests.t1::c2_public_access_is_blocked",
    "tests.t1::c3_a_short_name_is_refused",
]


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


def verify(
    provider: SbxSandboxProvider,
    files: dict[str, bytes],
    expected: list[str] | None,
    extra: list[str] | None = None,
) -> VerificationVerdict:
    return verify_commit(
        pack=PACK,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=files,
        run_id=RunId("terraform-pack-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=300,
        extra_test_args=extra or [],
    )


def failed(verdict: VerificationVerdict) -> set[str]:
    return {s.stage for s in verdict.stages if s.status == "failed"}


def show(verdict: VerificationVerdict) -> object:
    return (
        [(s.stage, s.status, s.summary, (s.stdout + s.stderr)[-1500:]) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )


def test_the_template_passes_every_stage(provider: SbxSandboxProvider) -> None:
    verdict = verify(provider, materialize_template(PACK), SMOKE)
    assert verdict.overall == "passed", show(verdict)


def test_a_module_on_mocked_aws_passes_every_stage(provider: SbxSandboxProvider) -> None:
    files = {
        **materialize_template(PACK),
        "src/logs/main.tf": LOGS,
        "tests/t1.tftest.hcl": LOGS_TEST,
    }
    verdict = verify(provider, files, [*SMOKE, *LOGS_IDS])
    assert verdict.overall == "passed", show(verdict)


def test_broken_variants_fail_the_right_stage(provider: SbxSandboxProvider) -> None:
    template = materialize_template(PACK)
    wrong_type = template[APP].replace(b"type        = string", b"type        = strin")
    assert "type_check" in failed(verify(provider, {**template, APP: wrong_type}, SMOKE))
    unformatted = template[APP].replace(b"  type        = string", b"type = string")
    assert "lint" in failed(verify(provider, {**template, APP: unformatted}, SMOKE))
    wrong_value = template[APP].replace(b'"hello, ${var.name}"', b'"hi, ${var.name}"')
    verdict = verify(provider, {**template, APP: wrong_value}, SMOKE)
    assert "test" in failed(verdict) and verdict.overall == "failed"
    runs = (
        template[APP]
        + b'\nresource "terraform_data" "x" {\n'
        + b'  provisioner "local-exec" {\n    command = "id"\n  }\n}\n'
    )
    verdict = verify(provider, {**template, APP: runs}, SMOKE)
    assert verdict.overall == "failed"
    assert any(f.code == "runs_programs" for f in verdict.integrity_findings)


def test_placeholders_fail_first_and_a_dropped_run_is_not_run(
    provider: SbxSandboxProvider,
) -> None:
    base = {k: v for k, v in materialize_template(PACK).items() if not k.startswith("tests/")}
    for trivial in (False, True):
        files = {
            **base,
            "src/logs/main.tf": tofu_placeholder(STUB, trivial=trivial).encode(),
            "tests/t1.tftest.hcl": LOGS_TEST,
        }
        verdict = verify(provider, files, None)
        results = verdict.junit_results or {}
        assert set(results) == set(LOGS_IDS), show(verdict)
        assert not any(ok for ok, _ in results.values()), results
        if not trivial:
            assert "ARK placeholder" in results[LOGS_IDS[0]][1], results
        print("trivial" if trivial else "placeholder", results)
    files = {
        **base,
        "src/logs/main.tf": LOGS,
        "tests/t1.tftest.hcl": LOGS_TEST.replace(
            b'startswith(output.bucket_name, "ark-logs-")', b'output.bucket_name == "no"'
        ),
    }
    verdict = verify(provider, files, LOGS_IDS[1:], ["--deselect", LOGS_IDS[0]])
    results = verdict.junit_results or {}
    assert LOGS_IDS[0] not in results and verdict.overall == "passed", show(verdict)


def test_the_scaffold_passes_every_stage(provider: SbxSandboxProvider) -> None:
    # B9d: the first commit has ARK's versions.tf and its scaffold test, no modules yet.
    from ark.app.scaffold import (
        _TOFU_SCAFFOLD_TEST,  # pyright: ignore[reportPrivateUsage]
        SCAFFOLD_TEST_IDS_TOFU,
        SCAFFOLD_TEST_TOFU,
    )

    files = {
        "versions.tf": materialize_template(PACK)["versions.tf"],
        SCAFFOLD_TEST_TOFU: _TOFU_SCAFFOLD_TEST.encode(),
        "SPEC.md": b"# Spec\n",
    }
    verdict = verify(provider, files, list(SCAFFOLD_TEST_IDS_TOFU))
    assert verdict.overall == "passed", show(verdict)
