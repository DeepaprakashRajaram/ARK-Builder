"""Output trimming before tool output enters the conversation (S2.3, §7.4)."""

from __future__ import annotations

import io
import tarfile
import uuid
from dataclasses import dataclass

from ark.domain.ports import Sandbox

MAX_OUTPUT_LINES = 200
MAX_OUTPUT_BYTES = 8 * 1024
SAVED_OUTPUT_DIR = ".ark-output"


@dataclass(frozen=True)
class TrimmedOutput:
    """Result of applying line/byte caps to tool output."""

    text: str
    trimmed: bool
    saved_path: str | None = None
    total_lines: int = 0
    total_bytes: int = 0


def _tar_one(rel_path: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo(name=rel_path)
        info.size = len(data)
        info.mode = 0o644
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def trim_output(
    text: str,
    sandbox: Sandbox,
    *,
    label: str = "output",
    max_lines: int = MAX_OUTPUT_LINES,
    max_bytes: int = MAX_OUTPUT_BYTES,
) -> TrimmedOutput:
    """Trim `text` if over `max_lines` or `max_bytes`, saving full text in `sandbox`."""
    raw = text.encode("utf-8")
    lines = text.splitlines(keepends=True)
    total_lines = len(lines)
    total_bytes = len(raw)

    if total_lines <= max_lines and total_bytes <= max_bytes:
        return TrimmedOutput(
            text=text,
            trimmed=False,
            saved_path=None,
            total_lines=total_lines,
            total_bytes=total_bytes,
        )

    safe_label = "".join(c if c.isalnum() or c in "-_" else "-" for c in label)[:24] or "output"
    saved_path = f"{SAVED_OUTPUT_DIR}/{safe_label}-{uuid.uuid4().hex[:8]}.txt"
    sandbox.put(_tar_one(saved_path, raw))

    head = "".join(lines[:max_lines])
    head_bytes = head.encode("utf-8")
    if len(head_bytes) > max_bytes:
        head = head_bytes[:max_bytes].decode("utf-8", errors="ignore")

    notice = (
        f"\n[output trimmed: {total_lines} lines, {total_bytes} bytes; "
        f"full output saved at {saved_path} — use read_file to inspect]"
    )
    return TrimmedOutput(
        text=head.rstrip("\n") + notice,
        trimmed=True,
        saved_path=saved_path,
        total_lines=total_lines,
        total_bytes=total_bytes,
    )


__all__ = [
    "MAX_OUTPUT_BYTES",
    "MAX_OUTPUT_LINES",
    "SAVED_OUTPUT_DIR",
    "TrimmedOutput",
    "trim_output",
]
