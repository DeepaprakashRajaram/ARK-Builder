"""The eight working tools as plain functions over `Sandbox` (S2.3, §7.3).

All file and command tools act strictly inside the sandbox via the `Sandbox`
port. `submit` and `dispute_test` only record signals for `app`; they can never
complete a task or mutate state.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ark.domain.errors import DomainError
from ark.domain.ports import Sandbox
from ark.domain.values import Command, ExportLimits, InfrastructureError, LimitHit

from .paths import PRUNED_DIRS, PathRejected, check_case_collision, validate_sandbox_path
from .trim import MAX_OUTPUT_BYTES, MAX_OUTPUT_LINES, SAVED_OUTPUT_DIR, trim_output

WORKING_TOOL_NAMES: tuple[str, ...] = (
    "list_files",
    "search",
    "read_file",
    "write_file",
    "edit_file",
    "run",
    "submit",
    "dispute_test",
)

MAX_RUN_TIMEOUT_S = 600
_INTERNAL_EXEC_CAP_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class ToolResult:
    """Result returned by one plain ARK tool call."""

    ok: bool
    text: str


@dataclass
class SessionSignals:
    """Signals recorded by `submit` and `dispute_test` for `app` to inspect."""

    _submitted: list[str] = field(default_factory=lambda: [])
    _disputes: list[tuple[str, str]] = field(default_factory=lambda: [])

    def record_submit(self, summary: str) -> None:
        self._submitted.append(summary)

    def record_dispute(self, test_name: str, reason: str) -> None:
        self._disputes.append((test_name, reason))

    @property
    def submitted(self) -> tuple[str, ...]:
        return tuple(self._submitted)

    @property
    def disputes(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._disputes)


@dataclass(frozen=True)
class ToolDef:
    """Metadata and handler for one plain ARK tool."""

    name: str
    description: str
    input_schema: Mapping[str, Any]
    handler: Callable[[Mapping[str, Any]], ToolResult]

    def call(self, args: Mapping[str, Any]) -> ToolResult:
        return self.handler(args)


@dataclass
class ToolContext:
    """Per-session dependencies injected into ARK's eight working tools."""

    sandbox: Sandbox
    signals: SessionSignals
    export_limits: ExportLimits = field(default_factory=ExportLimits)
    default_timeout_s: int = 120


def _tar_one(rel_path: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo(name=rel_path)
        info.size = len(data)
        info.mode = 0o644
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _is_saved_output_path(raw: str) -> bool:
    norm = raw.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm == SAVED_OUTPUT_DIR or norm.startswith(SAVED_OUTPUT_DIR + "/")


def _read_archive_files(
    sandbox: Sandbox,
    include: tuple[str, ...],
    limits: ExportLimits,
) -> dict[str, bytes]:
    archive = sandbox.get(include, limits)
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive.data), mode="r:*") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                raise PathRejected(f"link entry rejected in sandbox archive: {member.name!r}")
            if member.isdir():
                continue
            if not member.isreg():
                raise PathRejected(f"non-regular entry rejected: {member.name!r}")
            rel = validate_sandbox_path(member.name)
            extracted = tf.extractfile(member)
            files[rel] = extracted.read() if extracted is not None else b""
    return files


def _pruned_find_argv(*, with_size: bool = False) -> tuple[str, ...]:
    argv: list[str] = ["find", ".", "("]
    for idx, name in enumerate(PRUNED_DIRS):
        if idx > 0:
            argv.append("-o")
        argv.extend(("-name", name))
    argv.extend((")", "-prune", "-o", "-type", "f"))
    if with_size:
        argv.extend(("-printf", "%s\\t%p\\n"))
    else:
        argv.append("-print")
    return tuple(argv)


def _pruned_grep_argv(flag: str, pattern: str) -> tuple[str, ...]:
    return (
        "grep",
        flag,
        *(f"--exclude-dir={d}" for d in PRUNED_DIRS),
        "--",
        pattern,
        ".",
    )


def _exec_find_paths(sandbox: Sandbox) -> tuple[list[str], int]:
    res = sandbox.exec(Command(argv=_pruned_find_argv(), output_cap_bytes=_INTERNAL_EXEC_CAP_BYTES))
    if isinstance(res, InfrastructureError):
        raise RuntimeError(res.message)
    if isinstance(res, LimitHit):
        raise RuntimeError(f"limit hit: {res.limit}")
    valid: list[str] = []
    skipped = 0
    for line in res.stdout.splitlines():
        raw = line.strip()
        if not raw or _is_saved_output_path(raw):
            continue
        try:
            valid.append(validate_sandbox_path(raw))
        except PathRejected:
            skipped += 1
    return sorted(valid), skipped


def _trim_read_preview(text: str, rel: str) -> str:
    raw = text.encode("utf-8")
    lines = text.splitlines(keepends=True)
    if len(lines) <= MAX_OUTPUT_LINES and len(raw) <= MAX_OUTPUT_BYTES:
        return text
    head = "".join(lines[:MAX_OUTPUT_LINES])
    head_bytes = head.encode("utf-8")
    if len(head_bytes) > MAX_OUTPUT_BYTES:
        head = head_bytes[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore")
    return (
        head.rstrip("\n") + f"\n[file truncated: {rel} has {len(lines)} lines, {len(raw)} bytes; "
        "page with start_line and max_lines]"
    )


def build_working_tools(ctx: ToolContext) -> tuple[ToolDef, ...]:
    """Construct the eight plain working tools bound to `ctx`."""

    def list_files(args: Mapping[str, Any]) -> ToolResult:
        prefix = str(args.get("prefix", "")).strip()
        try:
            norm_prefix = validate_sandbox_path(prefix) if prefix else ""
            paths, skipped = _exec_find_paths(ctx.sandbox)
            names = [
                p
                for p in paths
                if not norm_prefix or p == norm_prefix or p.startswith(norm_prefix + "/")
            ]
            body = "\n".join(names) if names else "(empty)"
            if skipped:
                body += f"\n[skipped {skipped} invalid path(s)]"
            return ToolResult(True, trim_output(body, ctx.sandbox, label="list-files").text)
        except (PathRejected, DomainError, ValueError, RuntimeError) as exc:
            return ToolResult(False, f"rejected: {exc}")

    def search(args: Mapping[str, Any]) -> ToolResult:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return ToolResult(False, "pattern must be a non-empty string")
        regex = bool(args.get("regex", False))
        flag = "-rnE" if regex else "-rnF"
        try:
            res = ctx.sandbox.exec(
                Command(
                    argv=_pruned_grep_argv(flag, pattern),
                    output_cap_bytes=_INTERNAL_EXEC_CAP_BYTES,
                )
            )
            if isinstance(res, InfrastructureError):
                return ToolResult(False, f"search error: {res.message}")
            if isinstance(res, LimitHit):
                return ToolResult(False, f"search limit hit: {res.limit}")
            if res.code == 2:
                return ToolResult(False, f"search error: {res.stderr.strip()}")
            hits: list[str] = []
            skipped = 0
            for line in res.stdout.splitlines():
                parts = line.split(":", 2)
                if len(parts) < 3:
                    continue
                raw_path, lineno, content = parts
                if _is_saved_output_path(raw_path):
                    continue
                try:
                    rel = validate_sandbox_path(raw_path)
                except PathRejected:
                    skipped += 1
                    continue
                hits.append(f"{rel}:{lineno}:{content}")
            body = "\n".join(hits) if hits else "(no matches)"
            if skipped:
                body += f"\n[skipped {skipped} invalid path(s)]"
            return ToolResult(True, trim_output(body, ctx.sandbox, label="search").text)
        except (PathRejected, DomainError, ValueError, RuntimeError) as exc:
            return ToolResult(False, f"search error: {exc}")

    def read_file(args: Mapping[str, Any]) -> ToolResult:
        raw_path = args.get("path")
        if not isinstance(raw_path, str):
            return ToolResult(False, "path must be a string")
        try:
            rel = validate_sandbox_path(raw_path)
            files = _read_archive_files(ctx.sandbox, (rel,), ctx.export_limits)
        except (PathRejected, DomainError, ValueError, RuntimeError) as exc:
            return ToolResult(False, f"rejected: {exc}")
        if rel not in files:
            return ToolResult(False, f"file not found: {rel}")
        text = files[rel].decode("utf-8", errors="replace")
        start_line = args.get("start_line")
        max_lines = args.get("max_lines")
        if isinstance(start_line, int) or isinstance(max_lines, int):
            lines = text.splitlines(keepends=True)
            s = max(0, (start_line - 1) if isinstance(start_line, int) else 0)
            if isinstance(max_lines, int) and max_lines > 0:
                lines = lines[s : s + max_lines]
            else:
                lines = lines[s:]
            text = "".join(lines)
        return ToolResult(True, _trim_read_preview(text, rel))

    def write_file(args: Mapping[str, Any]) -> ToolResult:
        raw_path = args.get("path")
        content = args.get("content")
        if not isinstance(raw_path, str) or not isinstance(content, str):
            return ToolResult(False, "path and content must be strings")
        try:
            rel = validate_sandbox_path(raw_path)
            existing, _ = _exec_find_paths(ctx.sandbox)
            check_case_collision(rel, existing)
            ctx.sandbox.put(_tar_one(rel, content.encode("utf-8")))
        except (PathRejected, DomainError, ValueError, RuntimeError) as exc:
            return ToolResult(False, f"rejected: {exc}")
        return ToolResult(True, f"wrote {rel} ({len(content.encode('utf-8'))} bytes)")

    def edit_file(args: Mapping[str, Any]) -> ToolResult:
        raw_path = args.get("path")
        target = args.get("target")
        replacement = args.get("replacement")
        if (
            not isinstance(raw_path, str)
            or not isinstance(target, str)
            or not isinstance(replacement, str)
        ):
            return ToolResult(False, "path, target, and replacement must be strings")
        if not target:
            return ToolResult(False, "target must be non-empty")
        try:
            rel = validate_sandbox_path(raw_path)
            files = _read_archive_files(ctx.sandbox, (rel,), ctx.export_limits)
            if rel not in files:
                return ToolResult(False, f"file not found: {rel}")
            text = files[rel].decode("utf-8", errors="replace")
            count = text.count(target)
            if count == 0:
                return ToolResult(False, f"target not found in {rel}")
            if count > 1:
                return ToolResult(False, f"target matches {count} times in {rel}; make it unique")
            updated = text.replace(target, replacement, 1)
            ctx.sandbox.put(_tar_one(rel, updated.encode("utf-8")))
        except (PathRejected, DomainError, ValueError, RuntimeError) as exc:
            return ToolResult(False, f"rejected: {exc}")
        return ToolResult(True, f"edited {rel}")

    def run(args: Mapping[str, Any]) -> ToolResult:
        raw_argv = args.get("argv")
        if not isinstance(raw_argv, list) or not raw_argv:
            return ToolResult(False, "argv must be a non-empty list of strings")
        argv: list[str] = []
        for item in raw_argv:  # type: ignore[reportUnknownVariableType]
            if not isinstance(item, str):
                return ToolResult(False, "argv entries must be strings")
            argv.append(item)
        timeout_s = args.get("timeout_s")
        raw_timeout = (
            timeout_s
            if isinstance(timeout_s, int) and not isinstance(timeout_s, bool)
            else ctx.default_timeout_s
        )
        eff_timeout = max(1, min(raw_timeout, MAX_RUN_TIMEOUT_S))
        try:
            res = ctx.sandbox.exec(Command(argv=tuple(argv), timeout_s=eff_timeout))
            if isinstance(res, InfrastructureError):
                return ToolResult(False, f"infrastructure error: {res.message}")
            if isinstance(res, LimitHit):
                body = f"limit hit: {res.limit}\n{res.stdout}{res.stderr}"
                return ToolResult(False, trim_output(body, ctx.sandbox, label="run-limit").text)
            combined = f"exit={res.code}\n{res.stdout}"
            if res.stderr:
                combined += f"\n[stderr]\n{res.stderr}"
            trimmed = trim_output(combined, ctx.sandbox, label="run")
            return ToolResult(res.code == 0, trimmed.text)
        except (DomainError, ValueError, RuntimeError) as exc:
            return ToolResult(False, f"error: {exc}")

    def submit(args: Mapping[str, Any]) -> ToolResult:
        summary = str(args.get("summary", "")).strip() or "submitted"
        ctx.signals.record_submit(summary)
        return ToolResult(True, "submit signal recorded (verification decides completion)")

    def dispute_test(args: Mapping[str, Any]) -> ToolResult:
        test_name = str(args.get("test_name", "")).strip()
        reason = str(args.get("reason", "")).strip()
        if not test_name or not reason:
            return ToolResult(False, "test_name and reason must be non-empty strings")
        ctx.signals.record_dispute(test_name, reason)
        return ToolResult(True, f"dispute signal recorded for {test_name}")

    return (
        ToolDef(
            name="list_files",
            description="List files in the sandbox workspace.",
            input_schema={"type": "object", "properties": {"prefix": {"type": "string"}}},
            handler=list_files,
        ),
        ToolDef(
            name="search",
            description="Search sandbox workspace files for a string or regex.",
            input_schema={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "regex": {"type": "boolean"},
                },
                "required": ["pattern"],
            },
            handler=search,
        ),
        ToolDef(
            name="read_file",
            description="Read a file inside the sandbox workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "max_lines": {"type": "integer"},
                },
                "required": ["path"],
            },
            handler=read_file,
        ),
        ToolDef(
            name="write_file",
            description="Write a file inside the sandbox workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
        ),
        ToolDef(
            name="edit_file",
            description="Replace a unique string inside a sandbox workspace file.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "target": {"type": "string"},
                    "replacement": {"type": "string"},
                },
                "required": ["path", "target", "replacement"],
            },
            handler=edit_file,
        ),
        ToolDef(
            name="run",
            description="Run a command inside the sandbox workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "argv": {"type": "array", "items": {"type": "string"}},
                    "timeout_s": {"type": "integer"},
                },
                "required": ["argv"],
            },
            handler=run,
        ),
        ToolDef(
            name="submit",
            description="Signal that you are ready for ARK to verify the work.",
            input_schema={"type": "object", "properties": {"summary": {"type": "string"}}},
            handler=submit,
        ),
        ToolDef(
            name="dispute_test",
            description="Signal that a test appears to conflict with the specification.",
            input_schema={
                "type": "object",
                "properties": {
                    "test_name": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["test_name", "reason"],
            },
            handler=dispute_test,
        ),
    )


__all__ = [
    "MAX_RUN_TIMEOUT_S",
    "WORKING_TOOL_NAMES",
    "SessionSignals",
    "ToolContext",
    "ToolDef",
    "ToolResult",
    "build_working_tools",
]
