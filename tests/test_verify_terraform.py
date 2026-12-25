"""B9d: the Terraform pack's host-side readers, checks, parsers and stage wiring."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ark.app import acceptance_tests as at
from ark.app.acceptance_tests import good_failure, placeholder_files, tofu_test_names
from ark.app.plan import tofu_stub_reader
from ark.app.security_review import test_file as security_file
from ark.domain.design import BoundaryRules, ModuleRule
from ark.domain.intake import judge_scope
from ark.domain.plan import Mark, PlanTask, acceptance_test_file
from ark.domain.spec import check_spec, safety_problems
from ark.verify import load_pack
from ark.verify.integrity import DeclaredSymbol
from ark.verify.pack import PackError, ToolArchive, check_archive
from ark.verify.parsers import (
    parse_tofu_fmt,
    parse_tofu_test_json,
    parse_tofu_test_output,
    parse_tofu_validate,
)
from ark.verify.terraform import (
    extract_tofu_signatures,
    module_sources,
    resolve_source,
    strip_comments,
    tofu_decl_blocks,
    tofu_module_of,
    tofu_placeholder,
)
from ark.verify.terraform_integrity import (
    check_tofu_boundaries,
    check_tofu_integrity_lint,
    check_tofu_ledger,
    tofu_tree_signatures,
)
from ark.verify.toolchains import _UNPACK  # pyright: ignore[reportPrivateUsage]
from ark.verify.verifier import (
    _TOFU_STRIP_RUNS,  # pyright: ignore[reportPrivateUsage]
    _tofu_test_command,  # pyright: ignore[reportPrivateUsage]
)

ROOT = Path(__file__).resolve().parents[1]
NETWORK = """# a comment with a { brace
variable "cidr" {
  type        = string
  description = "The CIDR, like \\"10.0.0.0/16\\" {x}"
  validation {
    condition     = can(cidrnetmask(var.cidr))
    error_message = "Not a CIDR."
  }
}

variable "tags" {
  type = map(object({
    name = string
    size = optional(number, 1)
  }))
  default = {}
}

locals {
  doc = <<-EOT
    a heredoc with } and "quotes" and output "fake" {
  EOT
}

resource "aws_vpc" "this" {
  cidr_block = var.cidr
  tags       = { Name = "x-${var.cidr}" }
}

module "logs" {
  source = "../logs"
}

output "vpc_id" {
  description = "The VPC."
  value       = aws_vpc.this.id
  sensitive   = true
}
"""


def sigs(source: str, module: str = "network") -> dict[str, str]:
    return {s.qualname: s.signature for s in extract_tofu_signatures(module, source)}


def test_modules_are_folders_under_src() -> None:
    module_of = tofu_module_of()
    assert module_of("src/network/main.tf") == "network"
    assert module_of("src/net/core/vars.tf") == "net.core"
    assert module_of("src/main.tf") is None and module_of("versions.tf") is None
    assert module_of("tests/t1.tftest.hcl") is None


def test_variables_and_outputs_are_the_public_names() -> None:
    found = sigs(NETWORK)
    assert found == {
        "network.var.cidr": "network: variable cidr: string",
        "network.var.tags": (
            "network: variable tags: map(object({name = string, size = optional(number, 1)}))"
            " (optional)"
        ),
        "network.output.vpc_id": "network: output vpc_id (sensitive)",
    }


def test_layout_never_changes_a_signature() -> None:
    one = 'variable "t" {\n  type = object({ a = string, b = list(number) })\n}\n'
    many = (
        'variable "t" {\n  type = object({\n    a = string\n'
        "    b = list(\n      number,\n    )\n  })\n}\n"
    )
    assert sigs(one) == sigs(many)
    assert sigs(one) != sigs(one.replace("number", "string"))


def test_comments_strings_and_heredocs_are_not_code() -> None:
    assert "brace" not in strip_comments(NETWORK)
    assert "heredoc" not in strip_comments(NETWORK, strings=True)
    code = strip_comments(NETWORK, strings=True)
    assert "10.0.0.0/16" not in code and 'variable "' in code  # the quotes stay
    assert len(code) == len(NETWORK)  # offsets are kept, so lines stay right
    assert [n for n, _ in tofu_decl_blocks(NETWORK)] == ["var.cidr", "var.tags", "output.vpc_id"]


def test_module_sources_resolve_to_design_modules_only_when_local() -> None:
    assert module_sources(NETWORK) == [("../logs", 30)]
    assert resolve_source("src/network/main.tf", "../logs") == "logs"
    assert resolve_source("src/network/main.tf", "terraform-aws-modules/vpc/aws") is None
    assert resolve_source("src/network/main.tf", "../../outside") is None


STUB = """variable "name" {
  type        = string
  description = "The prefix."
}

output "bucket_name" {
  description = "The bucket."
  value       = null
}
"""


def test_placeholders_fail_on_arks_message_and_keep_only_the_interface() -> None:
    real = tofu_placeholder(NETWORK)
    assert real.count("ARK placeholder: not built yet") == 1
    assert 'condition     = terraform.workspace == "ark-placeholder"' in real
    assert "validation" not in real and "resource" not in real and "locals" not in real
    assert sigs(real) == sigs(NETWORK)
    empty = tofu_placeholder(STUB, trivial=True)
    assert 'value       = ""' in empty and "precondition" not in empty


def tree(**more: str) -> dict[str, bytes]:
    out = {"versions.tf": b"terraform {}\n", "src/network/main.tf": NETWORK.encode()}
    out.update({k.replace("__", "/") + ".tf": v.encode() for k, v in more.items()})
    return out


def test_the_ledger_finds_missing_and_changed_names() -> None:
    files = tree()
    actual = tofu_tree_signatures(files)
    good = DeclaredSymbol("network.var.cidr", actual["network.var.cidr"])
    assert check_tofu_ledger(files, [good]) == ()
    changed = DeclaredSymbol("network.var.cidr", "network: variable cidr: number")
    missing = DeclaredSymbol("network.output.subnets", "network: output subnets")
    assert [f.code for f in check_tofu_ledger(files, [changed, missing])] == [
        "ledger_signature_mismatch",
        "ledger_missing",
    ]


def test_module_sources_must_be_allowed_and_local() -> None:
    rules = BoundaryRules(
        (
            ModuleRule("logs", "logs", "logs", ()),
            ModuleRule("network", "network", "the VPC", ("logs",)),
        )
    )
    ok = tree(src__logs__main="")
    assert check_tofu_boundaries(ok, rules, source_roots=["src"]) == []
    remote = {
        **ok,
        "src/network/main.tf": b'module "vpc" {\n  source = "terraform-aws-modules/vpc/aws"\n}\n',
    }
    found = check_tofu_boundaries(remote, rules, source_roots=["src"])
    assert len(found) == 1 and "registry" in found[0].message
    backwards = {**ok, "src/logs/main.tf": b'module "n" {\n  source = "../network"\n}\n'}
    found = check_tofu_boundaries(backwards, rules, source_roots=["src"])
    assert len(found) == 1 and "'network'" in found[0].message


@pytest.mark.parametrize(
    ("path", "code", "kind"),
    [
        (
            "src/a/main.tf",
            'resource "x" "y" {\n  provisioner "local-exec" {}\n}\n',
            "runs_programs",
        ),
        ("src/a/main.tf", 'data "external" "x" {}\n', "runs_programs"),
        ("src/a/main.tf", 'provider "aws" {\n  secret_key = "abc"\n}\n', "credentials_in_code"),
        ("tests/t1.tftest.hcl", "override_module {\n  target = module.x\n}\n", "module_overridden"),
    ],
)
def test_refused_patterns_are_found(path: str, code: str, kind: str) -> None:
    found = check_tofu_integrity_lint({path: code.encode()})
    assert [f.code for f in found] == [kind]
    same = {path: code.encode()}
    assert check_tofu_integrity_lint(same, base_files=same) == ()


def test_a_pattern_in_a_comment_or_a_tests_variables_is_no_finding() -> None:
    files = {
        "src/a/main.tf": b'# provisioner "local-exec" is never used\nvariable "secret_key" {}\n',
        "tests/t1.tftest.hcl": b'run "x" {\n  variables {\n    password = "fake"\n  }\n}\n',
    }
    assert check_tofu_integrity_lint(files) == ()


# ------------------------------------------------------------------ parsers


def event(**fields: object) -> str:
    return json.dumps(fields)


ABSTRACT = event(test_abstract={"tests/t1.tftest.hcl": ["test_c1_a", "test_c2_b", "test_c3_c"]})


def diag(run: str, summary: str, detail: str, file: str, line: int) -> str:
    return event(
        **{"@testfile": "tests/t1.tftest.hcl", "@testrun": run},
        diagnostic={
            "severity": "error",
            "summary": summary,
            "detail": detail,
            "range": {"filename": file, "start": {"line": line}},
        },
    )


def run_event(run: str, status: str) -> str:
    return event(test_run={"path": "tests/t1.tftest.hcl", "run": run, "status": status})


def test_test_events_give_one_result_per_run() -> None:
    text = "\n".join(
        [
            ABSTRACT,
            run_event("test_c1_a", "pass"),
            run_event("test_c2_b", "fail"),
            diag("test_c2_b", "Test assertion failed", "expected 2", "tests/t1.tftest.hcl", 9),
            run_event("test_c3_c", "skip"),
            event(test_summary={"status": "fail", "passed": 1, "failed": 1, "skipped": 1}),
        ]
    )
    results, error = parse_tofu_test_json(text)
    assert error is None and results is not None
    assert results["tests.t1::test_c1_a"] == (True, "")
    ok, detail = results["tests.t1::test_c2_b"]
    assert not ok and detail == (
        "failure: Test assertion failed: expected 2 (at tests/t1.tftest.hcl:9)"
    )
    assert results["tests.t1::test_c3_c"][1].startswith("skipped")
    counts = parse_tofu_test_output(1, text)
    assert (counts.passed, counts.failed, counts.skipped, counts.ok) == (1, 1, 1, False)


def test_a_run_skipped_after_the_placeholder_failed_counts_as_failing_first() -> None:
    text = "\n".join(
        [
            ABSTRACT,
            run_event("test_c1_a", "fail"),
            diag(
                "test_c1_a",
                "Module output value precondition failed",
                "ARK placeholder: not built yet",
                "src/a/main.tf",
                4,
            ),
            run_event("test_c2_b", "skip"),
            run_event("test_c3_c", "skip"),
        ]
    )
    results, _ = parse_tofu_test_json(text)
    assert results is not None
    assert all(good_failure(d) for _, d in results.values())
    assert "earlier run" in results["tests.t1::test_c2_b"][1]


def test_runs_that_never_reported_fail_and_no_events_is_an_error() -> None:
    # OpenTofu 1.13 can crash mid-file (a null output in an assertion): no run passes.
    results, _ = parse_tofu_test_json(ABSTRACT)
    assert results is not None and not any(ok for ok, _ in results.values())
    assert parse_tofu_test_json("") == (None, "empty tofu test output")
    results, error = parse_tofu_test_json(event(type="version"))
    assert results is None and error is not None and "no run blocks" in error


def test_fmt_and_validate_report_files_and_lines() -> None:
    lint = parse_tofu_fmt(3, "src/a/main.tf\n--- old/src/a/main.tf\n+++ new/src/a/main.tf\n")
    assert not lint.ok and lint.issues == ("src/a/main.tf: not formatted (run tofu fmt)",)
    assert parse_tofu_fmt(0, "").ok
    text = "== src/a\n\nError: Unsupported argument\n\n  on main.tf line 3, in resource:\n"
    checked = parse_tofu_validate(1, text)
    assert checked.diagnostics == ("src/a/main.tf:3: Unsupported argument",)
    assert parse_tofu_validate(0, "== .\nSuccess! The configuration is valid.\n").ok


# ------------------------------------------------------------------ commands and archives


def test_ark_builds_the_test_command_and_strips_dropped_runs_from_a_copy() -> None:
    pack = load_pack(ROOT / "packs" / "terraform")
    plain = _tofu_test_command(pack.commands["test"], guest_json_path="/tmp/o", extra_test_args=[])  # noqa: S108
    assert "test -json -no-color" in plain[2] and "ark-tofu-run" not in plain[2]
    dropped = _tofu_test_command(
        pack.commands["test"],
        guest_json_path="/tmp/o",  # noqa: S108
        extra_test_args=["--deselect", "tests.t1::test_c1_a", "--deselect", "Bad name!"],
    )[2]
    assert "cp -a /workspace /tmp/ark-tofu-run" in dropped and "test_c1_a" in dropped
    assert "Bad name!" not in dropped
    with pytest.raises(PackError):
        _tofu_test_command(("tofu",), guest_json_path="x", extra_test_args=[])


def test_the_run_stripper_removes_only_the_named_runs(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    test = tmp_path / "tests" / "t1.tftest.hcl"
    test.write_text(
        'run "test_c1_a" {\n  assert {\n    condition     = output.x == "}"\n'
        '    error_message = "a {"\n  }\n}\n\nrun "test_c2_b" {\n}\n',
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, "-I", "-c", _TOFU_STRIP_RUNS, "test_c1_a"], cwd=tmp_path, check=True
    )
    assert tofu_test_names(test.read_text(encoding="utf-8")) == ["test_c2_b"]


def test_zip_toolchains_unpack_inside_their_folder_only(tmp_path: Path) -> None:
    import zipfile

    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as zf:
        info = zipfile.ZipInfo("terraform-provider-x_v1")
        info.external_attr = 0o755 << 16
        zf.writestr(info, b"binary")
    out = tmp_path / "out"
    subprocess.run([sys.executable, "-I", "-c", _UNPACK, str(good), str(out), "0"], check=True)
    assert (out / "terraform-provider-x_v1").read_bytes() == b"binary"
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../escaped", b"x")
    res = subprocess.run(
        [sys.executable, "-I", "-c", _UNPACK, str(bad), str(out), "0"], capture_output=True
    )
    assert res.returncode != 0 and not (tmp_path / "escaped").exists()


def test_the_pack_pins_every_archive_to_its_vendor() -> None:
    pack = load_pack(ROOT / "packs" / "terraform")
    urls = {t.name: t.url for t in pack.toolchains}
    assert urls["tofu"].startswith("https://github.com/opentofu/opentofu/releases/")
    assert urls["provider-aws"].startswith("https://releases.hashicorp.com/")
    assert pack.tofu_tests and pack.language == "terraform"
    with pytest.raises(PackError):
        check_archive(ToolArchive("x", "https://example.com/x.zip", "0" * 64, "/tmp/x"))  # noqa: S108


# ------------------------------------------------------------------ the stages


def test_terraform_stubs_are_variables_and_outputs_only() -> None:
    read = tofu_stub_reader()
    provided, problem = read("src/storage/main.tf", STUB)
    assert problem == "" and {p.qualname for p in provided} == {
        "storage.var.name",
        "storage.output.bucket_name",
    }
    assert "resource" in read("src/storage/main.tf", STUB + 'resource "a" "b" {}\n')[1]
    assert "module file" in read("versions.tf", STUB)[1]


def test_names_files_scope_and_failures() -> None:
    assert tofu_test_names('mock_provider "aws" {}\n\nrun "test_c1_a" {\n}\n# run "x" {\n') == [
        "test_c1_a"
    ]
    assert acceptance_test_file("T3", "terraform") == "tests/t3.tftest.hcl"
    assert security_file(1, "terraform") == "tests/security_1.tftest.hcl"
    assert good_failure("failure: Test assertion failed: x (at tests/t1.tftest.hcl:3)")
    assert good_failure("failure: Missing expected failure: var.name (at tests/t1.tftest.hcl:9)")
    assert not good_failure(
        "failure: Unsupported attribute: no output x (at tests/t1.tftest.hcl:4)"
    )
    assert not good_failure("skipped: not run, as an earlier run in this file failed")
    scope = load_scope()
    for name in ("terraform", "OpenTofu", "hcl"):
        reply = json.dumps({"kind": "infrastructure", "language": name})
        verdict = judge_scope(reply, scope)
        assert verdict is not None and verdict.supported and verdict.language == "terraform"


def load_scope() -> Any:
    from ark.app.intake import scope_from_packs

    return scope_from_packs(ROOT / "packs")


def test_an_infrastructure_spec_needs_its_validation_criterion() -> None:
    def spec(texts: list[str]) -> Any:
        raw = {
            "goals": ["g"],
            "criteria": [
                {"id": f"C{i}", "text": t, "check": "test", "source": "brief"}
                for i, t in enumerate(texts, start=1)
            ],
            "assumptions": [],
            "out_of_scope": [],
        }
        checked = check_spec(raw, stored=True)
        assert checked.spec is not None
        return checked.spec

    assert len(safety_problems(spec(["the bucket is private"]), "infrastructure")) == 1
    assert safety_problems(spec(["an invalid CIDR is refused"]), "infrastructure") == []


def task(stub: str = STUB) -> PlanTask:
    return PlanTask(
        tid="T1",
        title="Storage",
        goal="A bucket.",
        criteria=("C1",),
        depends_on=(),
        write_set=("src/storage/main.tf",),
        provides=(),
        stubs={"src/storage/main.tf": stub},
        uses=(),
        mark=Mark.ROUTINE,
        mark_reason="small",
        refactor=False,
        instructions="Build it.",
        language="terraform",
    )


def test_placeholders_add_only_what_a_built_module_lacks() -> None:
    built = b'variable "name" {\n  type = string\n}\n\nresource "aws_s3_bucket" "b" {}\n'
    out = placeholder_files(task(), {"src/storage/main.tf": built})["src/storage/main.tf"]
    text = out.decode()
    assert text.startswith(built.decode()) and text.count('variable "name"') == 1
    assert 'output "bucket_name"' in text and "ARK placeholder" in text
    fresh = placeholder_files(task(), {})["src/storage/main.tf"].decode()
    assert fresh.count('variable "name"') == 1


GOOD_TEST = """mock_provider "aws" {}

run "test_c1_bucket" {
  module {
    source = "./src/storage"
  }

  assert {
    condition     = output.bucket_name != ""
    error_message = "a bucket"
  }
}
"""


def view() -> Any:
    return at._TaskView(  # pyright: ignore[reportPrivateUsage]
        task(),
        ("C1",),
        (),
        frozenset({"storage.output.bucket_name"}),
        frozenset({"storage.output", "storage"}),
        frozenset({"storage"}),
        False,
    )


def test_a_test_file_needs_the_mock_and_only_this_tasks_modules() -> None:
    assert at.static_problems(GOOD_TEST, view()) == []
    no_mock = GOOD_TEST.replace('mock_provider "aws" {}\n', "")
    assert any("mock_provider" in p for p in at.static_problems(no_mock, view()))
    other = GOOD_TEST.replace("./src/storage", "./src/network")
    assert any("not a module this task may test" in p for p in at.static_problems(other, view()))
