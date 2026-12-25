"""Action fingerprinting, loop detection, turn/token caps, and handover notes (S2.4, §7.4-7.5)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

LOOP_REPEAT_LIMIT = 3
MAX_SESSION_TURNS = 60
MAX_PROMPT_TOKENS = 80_000
MAX_SUMMARY_CHARS = 1_200


class LoopReason(StrEnum):
    IDENTICAL_REPEAT = "identical_repeat"
    TWO_STEP_CYCLE = "two_step_cycle"
    TURN_CAP = "turn_cap"
    TOKEN_CAP = "token_cap"  # noqa: S105  enum label, not a secret


@dataclass(frozen=True)
class ActionFingerprint:
    """`(tool, normalised arguments, workspace hash, result signature)` (§7.5)."""

    tool: str
    normalized_args: str
    workspace_hash: str
    result_sig: str


@dataclass(frozen=True)
class LoopStop:
    """Returned by `LoopDetector` when a session must stop."""

    reason: LoopReason
    count: int
    detail: str


def normalize_args(args: Mapping[str, Any]) -> str:
    """Deterministic canonical JSON representation of tool arguments."""
    return json.dumps(dict(args), sort_keys=True, separators=(",", ":"), default=str)


_TRIM_NOTICE_RE = re.compile(
    r"\n\[output trimmed: \d+ lines, \d+ bytes; "
    r"full output saved at \.ark-output/[^\]\s]+ — use read_file to inspect\]$"
)


def result_signature(ok: bool, text: str) -> str:
    """Short stable hash representing a tool call's outcome and output (ignoring trim notice)."""
    cleaned = _TRIM_NOTICE_RE.sub("", text)
    digest = hashlib.sha256(cleaned.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{'ok' if ok else 'err'}:{digest}"


class LoopDetector:
    """Stops repeated actions, two-step cycles, turn caps, and prompt-token caps."""

    def __init__(
        self,
        *,
        repeat_limit: int = LOOP_REPEAT_LIMIT,
        max_turns: int = MAX_SESSION_TURNS,
        max_prompt_tokens: int = MAX_PROMPT_TOKENS,
    ) -> None:
        if repeat_limit < 2:
            raise ValueError("repeat_limit must be at least 2")
        if max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        if max_prompt_tokens < 1:
            raise ValueError("max_prompt_tokens must be at least 1")
        self._repeat_limit = repeat_limit
        self._max_turns = max_turns
        self._max_prompt_tokens = max_prompt_tokens
        self._history: list[ActionFingerprint] = []

    def record(
        self,
        tool: str,
        args: Mapping[str, Any],
        workspace_hash: str,
        res_sig: str,
    ) -> LoopStop | None:
        fp = ActionFingerprint(
            tool=tool,
            normalized_args=normalize_args(args),
            workspace_hash=workspace_hash,
            result_sig=res_sig,
        )
        self._history.append(fp)

        # Check consecutive identical fingerprints.
        k = self._repeat_limit
        if len(self._history) >= k and all(h == fp for h in self._history[-k:]):
            return LoopStop(
                reason=LoopReason.IDENTICAL_REPEAT,
                count=k,
                detail=f"{tool} repeated {k} times with identical state and result",
            )

        # Check two-step cycle (A, B) repeated k times.
        cycle_len = 2 * k
        if len(self._history) >= cycle_len:
            tail = self._history[-cycle_len:]
            pair = (tail[0], tail[1])
            if pair[0] != pair[1] and all(tail[i] == pair[i % 2] for i in range(cycle_len)):
                return LoopStop(
                    reason=LoopReason.TWO_STEP_CYCLE,
                    count=k,
                    detail=(f"two-step cycle ({pair[0].tool}, {pair[1].tool}) repeated {k} times"),
                )
        return None

    def record_turn(self, turn_number: int) -> LoopStop | None:
        if turn_number >= self._max_turns:
            return LoopStop(
                reason=LoopReason.TURN_CAP,
                count=turn_number,
                detail=f"session reached hard cap of {self._max_turns} turns",
            )
        return None

    def record_prompt_tokens(self, prompt_tokens: int) -> LoopStop | None:
        if prompt_tokens >= self._max_prompt_tokens:
            return LoopStop(
                reason=LoopReason.TOKEN_CAP,
                count=prompt_tokens,
                detail=(
                    f"session reached {prompt_tokens} prompt tokens "
                    f"(limit {self._max_prompt_tokens})"
                ),
            )
        return None


@dataclass(frozen=True)
class HandoverNote:
    """Recorded facts plus one short model summary for a replacement session (§7.4)."""

    criteria: tuple[str, ...]
    changed_files: tuple[str, ...]
    last_failure: str
    model_summary: str

    def render(self) -> str:
        crit = "\n".join(f"- {c}" for c in self.criteria) if self.criteria else "- (none recorded)"
        files = (
            "\n".join(f"- {f}" for f in self.changed_files)
            if self.changed_files
            else "- (no changed files)"
        )
        failure = self.last_failure.strip() or "(none)"
        summary = self.model_summary.strip()[:MAX_SUMMARY_CHARS] or "(no summary)"
        return (
            "## Handover Note\n\n"
            f"### Criteria\n{crit}\n\n"
            f"### Changed Files\n{files}\n\n"
            f"### Last Failure\n{failure}\n\n"
            f"### Summary\n{summary}"
        )


def build_handover_note(
    *,
    criteria: Sequence[str],
    changed_files: Sequence[str],
    last_failure: str = "",
    model_summary: str = "",
) -> HandoverNote:
    return HandoverNote(
        criteria=tuple(criteria),
        changed_files=tuple(changed_files),
        last_failure=last_failure,
        model_summary=model_summary.strip()[:MAX_SUMMARY_CHARS],
    )


__all__ = [
    "LOOP_REPEAT_LIMIT",
    "MAX_PROMPT_TOKENS",
    "MAX_SESSION_TURNS",
    "MAX_SUMMARY_CHARS",
    "ActionFingerprint",
    "HandoverNote",
    "LoopDetector",
    "LoopReason",
    "LoopStop",
    "build_handover_note",
    "normalize_args",
    "result_signature",
]
