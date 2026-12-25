"""Approvals bound to exactly the content shown (PRD FR-09; ARCHITECTURE §8.4).

ARK renders what it asks the user to approve, hashes it, and stores the hash
with the request. `decide` refuses a decision unless the dashboard returns the
same hash, so a decision made against an older view cannot count. Any later
change to the content changes the hash, and the approval no longer covers it.
"""

from __future__ import annotations

import difflib
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import NewType

from .errors import StaleApproval

ApprovalHash = NewType("ApprovalHash", str)

_DOMAIN_TAG = b"ark-approval-v1\x00"


class ApprovalKind(StrEnum):
    DIRECTION = "direction"  # spec and architecture (FR-08)
    PLAN = "plan"  # tasks, packages and usage limits (FR-08)
    PACKAGE = "package"  # a package added after the plan (FR-28)
    RESEARCH = "research"  # continue, change or stop after a doubtful brief (FR-44)


class Decision(StrEnum):
    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"
    STOP = "stop"


def content_hash(kind: ApprovalKind, documents: Mapping[str, str]) -> ApprovalHash:
    """Hash a set of named documents for one kind of approval.

    - Order-independent: documents are hashed in sorted name order.
    - Unambiguous: the kind, each name and each body are length-prefixed, so
      moving text between a name and its body changes the hash.
    - CRLF is treated as LF, so the same text saved on Windows hashes the same.
      Every other byte counts.
    """
    if not documents:
        raise ValueError("nothing to approve")
    digest = hashlib.sha256(_DOMAIN_TAG + _field(kind.value))
    for name in sorted(documents):
        if not name:
            raise ValueError("document names must not be empty")
        digest.update(_field(name))
        digest.update(_field(documents[name].replace("\r\n", "\n")))
    return ApprovalHash("sha256:" + digest.hexdigest())


def _field(text: str) -> bytes:
    data = text.encode("utf-8")
    return len(data).to_bytes(8, "big") + data


MAX_DIFF_LINES = 400


def document_changes(before: Mapping[str, str], after: Mapping[str, str]) -> str:
    """What changed between two versions of a set of documents (FR-09 re-approval).

    Markdown: one line per document (changed, unchanged, new or removed), and a
    unified diff for each changed one, so the user reviews only the differences.
    CRLF counts as LF, as in `content_hash`.
    """
    lines: list[str] = []
    for name in sorted({*before, *after}):
        old = before.get(name)
        new = after.get(name)
        if old is None:
            lines.append(f"- `{name}`: new")
            continue
        if new is None:
            lines.append(f"- `{name}`: removed")
            continue
        old_lines = old.replace("\r\n", "\n").splitlines()
        new_lines = new.replace("\r\n", "\n").splitlines()
        if old_lines == new_lines:
            lines.append(f"- `{name}`: unchanged")
            continue
        diff = list(difflib.unified_diff(old_lines, new_lines, "before", "after", n=2, lineterm=""))
        shown = diff[:MAX_DIFF_LINES]
        if len(diff) > len(shown):
            shown.append(f"... {len(diff) - len(shown)} more diff lines; the full text is below")
        lines += [f"- `{name}`: changed", "", "```diff", *shown, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


@dataclass(frozen=True)
class ApprovalRequest:
    kind: ApprovalKind
    content_hash: ApprovalHash


@dataclass(frozen=True)
class Approval:
    kind: ApprovalKind
    content_hash: ApprovalHash
    decision: Decision


def decide(request: ApprovalRequest, presented_hash: str, decision: Decision) -> Approval:
    """Record a decision, provided it was made on the content the request covers."""
    if presented_hash != request.content_hash:
        raise StaleApproval(
            f"{request.kind} decision was made on {presented_hash!r}, "
            f"but the request covers {request.content_hash!r}"
        )
    return Approval(request.kind, request.content_hash, decision)


def still_covers(approval: Approval, current_hash: ApprovalHash) -> bool:
    """True only for an approval whose content is unchanged since (FR-09)."""
    return approval.decision is Decision.APPROVE and approval.content_hash == current_hash
