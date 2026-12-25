"""Tests for §7.4 prompt ordering and frozen repository snapshot (S2.3)."""

from __future__ import annotations

import io
import tarfile

from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.agent.prompt import (
    SNAPSHOT_MAX_ENTRIES,
    PromptParts,
    build_session_prompt,
    build_snapshot,
)
from ark.agent.roles import SessionKind, role_config
from ark.domain.ids import RunId
from ark.domain.values import SandboxSpec


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_prompt_sections_follow_architecture_7_4_stability_order() -> None:
    parts = PromptParts(
        system_rules="SYS-MARK",
        tools_summary="TOOLS-MARK",
        pack_guidance="PACK-MARK",
        skills_summary="SKILLS-MARK",
        task_brief="BRIEF-MARK",
        design_and_ledger="DESIGN-MARK",
        snapshot_text="SNAP-MARK",
        conversation="CONV-MARK",
    )
    rendered = build_session_prompt(parts)
    markers = [
        "SYS-MARK",
        "TOOLS-MARK",
        "PACK-MARK",
        "SKILLS-MARK",
        "BRIEF-MARK",
        "DESIGN-MARK",
        "SNAP-MARK",
        "CONV-MARK",
    ]
    positions = [rendered.index(m) for m in markers]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(markers)


def test_snapshot_is_frozen_across_subsequent_sandbox_writes() -> None:
    provider = FakeSandboxProvider()
    sb = provider.create(
        SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=RunId("r1"), label="b")
    )
    sb.put(_tar({"src/a.py": b"def alpha():\n    return 1\n", "README.md": b"# Demo\n"}))

    snap = build_snapshot(sb)
    rendered_before = snap.render()
    assert "src/a.py" in rendered_before
    assert "README.md" in rendered_before

    # Modify the sandbox after the snapshot is captured.
    sb.put(_tar({"src/new_file.py": b"X = 99\n"}))
    rendered_after = snap.render()
    assert rendered_after == rendered_before
    assert "src/new_file.py" not in rendered_after


def test_routine_worker_prompt_includes_terse_output_rule() -> None:
    cfg = role_config(SessionKind.ROUTINE_TASK)
    parts = PromptParts(
        system_rules="base rules",
        tools_summary="tools",
        pack_guidance="",
        skills_summary="",
        task_brief="task",
        design_and_ledger="",
        snapshot_text="",
        conversation="",
        terse_output=cfg.terse_output,
    )
    rendered = build_session_prompt(parts)
    assert "no preamble" in rendered.lower()


def test_snapshot_caps_entries_and_reports_more_files() -> None:
    provider = FakeSandboxProvider()
    sb = provider.create(
        SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=RunId("r2"), label="b")
    )
    sb.put(_tar({f"src/m{i:04d}.py": b"x = 1\n" for i in range(SNAPSHOT_MAX_ENTRIES + 25)}))
    snap = build_snapshot(sb)
    rendered = snap.render()
    assert "25 more file" in rendered
    assert "src/m0000.py" in rendered
    assert "6B" in rendered
