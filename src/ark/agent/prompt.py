"""Prompt assembly in §7.4 stability order and frozen repo snapshot (S2.3)."""

from __future__ import annotations

from dataclasses import dataclass

from ark.domain.ports import Sandbox
from ark.domain.values import Command, ExportLimits, InfrastructureError, LimitHit

from .paths import PRUNED_DIRS, PathRejected, validate_sandbox_path
from .trim import SAVED_OUTPUT_DIR

SNAPSHOT_MAX_ENTRIES = 500
SNAPSHOT_MAX_BYTES = 20 * 1024
_SNAPSHOT_EXEC_CAP_BYTES = 16 * 1024 * 1024

TERSE_OUTPUT_RULE = (
    "Output rules: no preamble, no recap, no pleasantries. Fragments are fine. "
    "One finding per line: `problem -> fix`. Keep code, names and numbers exact."
)


@dataclass(frozen=True)
class FileSummary:
    path: str
    size_bytes: int
    first_line: str


@dataclass(frozen=True)
class RepoSnapshot:
    """Immutable repository snapshot captured once at session start (§7.4)."""

    entries: tuple[FileSummary, ...]
    omitted_count: int = 0

    def render(self) -> str:
        if not self.entries and self.omitted_count == 0:
            return "(empty workspace)"
        lines: list[str] = []
        used = 0
        omitted = self.omitted_count
        for idx, entry in enumerate(self.entries):
            if idx >= SNAPSHOT_MAX_ENTRIES:
                omitted += len(self.entries) - idx
                break
            summary = f" — {entry.first_line}" if entry.first_line else ""
            line = f"{entry.path} ({entry.size_bytes}B){summary}"
            cost = len((line + "\n").encode("utf-8"))
            if lines and used + cost > SNAPSHOT_MAX_BYTES - 64:
                omitted += len(self.entries) - idx
                break
            lines.append(line)
            used += cost
        if omitted:
            lines.append(f"... and {omitted} more file(s)")
        return "\n".join(lines)


def _pruned_find_size_argv() -> tuple[str, ...]:
    argv: list[str] = ["find", ".", "("]
    for idx, name in enumerate(PRUNED_DIRS):
        if idx > 0:
            argv.append("-o")
        argv.extend(("-name", name))
    argv.extend((")", "-prune", "-o", "-type", "f", "-printf", "%s\\t%p\\n"))
    return tuple(argv)


def build_snapshot(
    sandbox: Sandbox,
    *,
    limits: ExportLimits | None = None,
) -> RepoSnapshot:
    """Capture a frozen tree + size snapshot from `sandbox`, pruning deps/caches."""
    del limits
    res = sandbox.exec(
        Command(argv=_pruned_find_size_argv(), output_cap_bytes=_SNAPSHOT_EXEC_CAP_BYTES)
    )
    if isinstance(res, InfrastructureError) or isinstance(res, LimitHit):
        return RepoSnapshot(())
    entries: list[FileSummary] = []
    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        size = 0
        raw = line
        if "\t" in line:
            size_str, raw = line.split("\t", 1)
            if size_str.isdigit():
                size = int(size_str)
        norm = raw.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if norm == SAVED_OUTPUT_DIR or norm.startswith(SAVED_OUTPUT_DIR + "/"):
            continue
        try:
            rel = validate_sandbox_path(raw)
        except PathRejected:
            continue
        entries.append(FileSummary(path=rel, size_bytes=size, first_line=""))
    entries.sort(key=lambda e: e.path)
    return RepoSnapshot(tuple(entries))


@dataclass(frozen=True)
class PromptParts:
    """Prompt sections ordered from most to least stable (ARCHITECTURE §7.4)."""

    system_rules: str
    tools_summary: str
    pack_guidance: str
    skills_summary: str
    task_brief: str
    design_and_ledger: str
    snapshot_text: str
    conversation: str
    terse_output: bool = False


def build_session_prompt(parts: PromptParts) -> str:
    """Render `parts` strictly in §7.4 order so prompt caches stay warm."""
    system_block = parts.system_rules.strip()
    if parts.terse_output:
        system_block = f"{system_block}\n\n{TERSE_OUTPUT_RULE}".strip()

    sections = (
        ("System Rules", system_block),
        ("Tools", parts.tools_summary.strip()),
        ("Pack Guidance", parts.pack_guidance.strip()),
        ("Skills", parts.skills_summary.strip()),
        ("Task Brief", parts.task_brief.strip()),
        ("Design and Ledger", parts.design_and_ledger.strip()),
        ("Repository Snapshot", parts.snapshot_text.strip()),
        ("Conversation", parts.conversation.strip()),
    )
    rendered = [f"## {title}\n{body}" for title, body in sections if body]
    return "\n\n".join(rendered)


__all__ = [
    "SNAPSHOT_MAX_BYTES",
    "SNAPSHOT_MAX_ENTRIES",
    "TERSE_OUTPUT_RULE",
    "FileSummary",
    "PromptParts",
    "RepoSnapshot",
    "build_session_prompt",
    "build_snapshot",
]
