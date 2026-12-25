"""Real `sbx` sandbox test for B9c: a data pipeline's tests write in a temporary folder.

A pipeline is tested on files its tests write in their language's temporary
folder (`tmp_path`, `mkdtempSync`, `t.TempDir()`, `std::env::temp_dir()`).
This checks each pack's hardened test run allows that, through `verify_commit`
exactly as the build runs it, and that a pipeline written as ARK's design rules
ask (a temporary file, then a rename) passes every stage. Excluded from the
default `tools/check.py` suite; run with `-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.verifier import verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"

pytestmark = pytest.mark.sandbox

PY_APP = b'''"""A tiny pipeline: it doubles each quantity."""

from __future__ import annotations

import os
from pathlib import Path


def run(source: Path, target: Path) -> int:
    """Write each `name,qty` line with qty doubled; return the rows written."""
    lines = [line for line in source.read_text(encoding="utf-8").splitlines() if line]
    out = ""
    for line in lines:
        name, qty = line.split(",", 1)
        out += f"{name},{int(qty) * 2}\\n"
    partial = target.with_suffix(".part")
    partial.write_text(out, encoding="utf-8")
    os.replace(partial, target)
    return len(lines)


def hello() -> str:
    """Return a readiness marker."""
    return "ok"


__all__ = ["hello", "run"]
'''

PY_TEST = b'''"""The pipeline runs on files in a temporary folder."""

from __future__ import annotations

from pathlib import Path

from app import run


def test_c1_doubles_and_is_the_same_twice(tmp_path: Path) -> None:
    source = tmp_path / "in.csv"
    source.write_text("pen,2\\ncup,5\\n", encoding="utf-8")
    target = tmp_path / "out.csv"
    assert run(source, target) == 2
    first = target.read_text(encoding="utf-8")
    run(source, target)
    assert first == target.read_text(encoding="utf-8") == "pen,4\\ncup,10\\n"
    assert not (tmp_path / "out.part").exists()
'''

TS_APP = b"""import { readFileSync, renameSync, writeFileSync } from "node:fs";

export function run(source: string, target: string): number {
  const lines = readFileSync(source, "utf8")
    .split("\\n")
    .filter((line) => line !== "");
  let out = "";
  for (const line of lines) {
    const [name, qty] = line.split(",");
    out += `${name},${Number(qty) * 2}\\n`;
  }
  writeFileSync(`${target}.part`, out);
  renameSync(`${target}.part`, target);
  return lines.length;
}

export function hello(): string {
  return "ok";
}
"""

TS_TEST = b"""import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { run } from "../src/app/index.ts";

test("smoke_hello", () => {
  const dir = mkdtempSync(join(tmpdir(), "t-"));
  const source = join(dir, "in.csv");
  const target = join(dir, "out.csv");
  writeFileSync(source, "pen,2\\ncup,5\\n");
  assert.equal(run(source, target), 2);
  const first = readFileSync(target, "utf8");
  run(source, target);
  assert.equal(readFileSync(target, "utf8"), first);
  assert.equal(first, "pen,4\\ncup,10\\n");
});
"""

GO_APP = b"""// Package app is a tiny pipeline: it doubles each quantity.
package app

import (
\t"fmt"
\t"os"
\t"strconv"
\t"strings"
)

// Hello returns a readiness marker.
func Hello() string {
\treturn "ok"
}

// Run writes each name,qty line with qty doubled and returns the rows written.
func Run(source, target string) (int, error) {
\tdata, err := os.ReadFile(source)
\tif err != nil {
\t\treturn 0, err
\t}
\tvar out strings.Builder
\trows := 0
\tfor _, line := range strings.Split(string(data), "\\n") {
\t\tif line == "" {
\t\t\tcontinue
\t\t}
\t\tname, qty, _ := strings.Cut(line, ",")
\t\tn, err := strconv.Atoi(qty)
\t\tif err != nil {
\t\t\treturn rows, fmt.Errorf("line %d: %w", rows+1, err)
\t\t}
\t\tfmt.Fprintf(&out, "%s,%d\\n", name, n*2)
\t\trows++
\t}
\tif err := os.WriteFile(target+".part", []byte(out.String()), 0o644); err != nil {
\t\treturn rows, err
\t}
\treturn rows, os.Rename(target+".part", target)
}
"""

GO_TEST = b"""package smoke

import (
\t"os"
\t"path/filepath"
\t"testing"

\t"ark-project/src/app"
)

func TestSmoke_hello(t *testing.T) {
\tdir := t.TempDir()
\tsource := filepath.Join(dir, "in.csv")
\ttarget := filepath.Join(dir, "out.csv")
\tif err := os.WriteFile(source, []byte("pen,2\\ncup,5\\n"), 0o644); err != nil {
\t\tt.Fatal(err)
\t}
\tfor range 2 {
\t\tif n, err := app.Run(source, target); err != nil || n != 2 {
\t\t\tt.Fatalf("Run = %d, %v; want 2, nil", n, err)
\t\t}
\t}
\tgot, err := os.ReadFile(target)
\tif err != nil || string(got) != "pen,4\\ncup,10\\n" {
\t\tt.Fatalf("output %q, %v", got, err)
\t}
}
"""

RUST_APP = b"""//! A tiny pipeline: it doubles each quantity.

use std::fs;
use std::io;
use std::path::Path;

/// Returns a readiness marker.
pub fn hello() -> &'static str {
    "ok"
}

/// Writes each `name,qty` line with qty doubled and returns the rows written.
pub fn run(source: &Path, target: &Path) -> io::Result<usize> {
    let text = fs::read_to_string(source)?;
    let mut out = String::new();
    let mut rows = 0;
    for line in text.lines().filter(|l| !l.is_empty()) {
        let (name, qty) = line.split_once(',').unwrap_or((line, "0"));
        let qty: i64 = qty
            .parse()
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        out.push_str(name);
        out.push(',');
        out.push_str(&(qty * 2).to_string());
        out.push('\\n');
        rows += 1;
    }
    let partial = target.with_extension("part");
    fs::write(&partial, out)?;
    fs::rename(&partial, target)?;
    Ok(rows)
}
"""

RUST_TEST = b"""use ark_project::app;

#[test]
fn smoke_hello() {
    let dir = std::env::temp_dir().join("ark-smoke-pipeline");
    std::fs::create_dir_all(&dir).expect("temp folder");
    let source = dir.join("in.csv");
    let target = dir.join("out.csv");
    std::fs::write(&source, "pen,2\\ncup,5\\n").expect("input written");
    assert_eq!(app::run(&source, &target).expect("first run"), 2);
    let first = std::fs::read_to_string(&target).expect("output");
    app::run(&source, &target).expect("second run");
    assert_eq!(std::fs::read_to_string(&target).expect("output"), first);
    assert_eq!(first, "pen,4\\ncup,10\\n");
}
"""


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


@pytest.mark.parametrize(
    ("pack_id", "files", "expected"),
    [
        (
            "python",
            {"src/app/__init__.py": PY_APP, "tests/test_smoke.py": PY_TEST},
            ["tests/test_smoke.py::test_c1_doubles_and_is_the_same_twice"],
        ),
        (
            "typescript",
            {"src/app/index.ts": TS_APP, "tests/smoke.test.ts": TS_TEST},
            ["tests.smoke.test.ts::smoke_hello"],
        ),
        (
            "go",
            {"src/app/app.go": GO_APP, "tests/smoke/smoke_test.go": GO_TEST},
            ["tests.smoke::TestSmoke_hello"],
        ),
        (
            "rust",
            {"src/app/mod.rs": RUST_APP, "tests/smoke.rs": RUST_TEST},
            ["tests.smoke::smoke_hello"],
        ),
    ],
)
def test_a_pipeline_tested_in_a_temporary_folder_passes_every_stage(
    provider: SbxSandboxProvider, pack_id: str, files: dict[str, bytes], expected: list[str]
) -> None:
    pack = load_pack(REPO / "packs" / pack_id)
    verdict = verify_commit(
        pack=pack,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files={**materialize_template(pack), **files},
        run_id=RunId(f"pipeline-{pack_id}-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=expected,
        timeout_s=300,
    )
    assert verdict.overall == "passed", (
        [(s.stage, s.status, s.summary) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )
