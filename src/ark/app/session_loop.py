"""Session loop supervision, handover, pause/restart, and cancel (S2.4, §7.4-7.5)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from ark.agent.loop import (
    MAX_PROMPT_TOKENS,
    MAX_SESSION_TURNS,
    HandoverNote,
    LoopDetector,
    LoopReason,
    LoopStop,
    build_handover_note,
    result_signature,
)
from ark.agent.paths import PRUNED_DIRS
from ark.agent.tools import SessionSignals, ToolContext, ToolDef, ToolResult, build_working_tools
from ark.agent.trim import SAVED_OUTPUT_DIR
from ark.app.limits import (
    Clock,
    SessionBlocked,
    SessionOutcome,
    run_limited_session,
)
from ark.domain.ids import RunId, TaskId
from ark.domain.limits import LimitConfig
from ark.domain.ports import AgentRunner, Sandbox, Store
from ark.domain.run import PauseReason, RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.values import (
    Command,
    Event,
    InfrastructureError,
    LimitHit,
    Listener,
    SessionEvent,
    SessionSpec,
    StateChange,
)

_WS_HASH_CAP_BYTES = 16 * 1024 * 1024


def _default_clock() -> datetime:
    return datetime.now(UTC)


class SessionRunState(StrEnum):
    COMPLETED = "completed"
    BLOCKED = "blocked"
    LOOP_STOPPED = "loop_stopped"
    TURN_CAP = "turn_cap"
    TOKEN_CAP = "token_cap"  # noqa: S105  enum label, not a secret


@dataclass(frozen=True)
class GuardedSessionOutcome:
    state: SessionRunState
    limit_outcome: SessionOutcome
    stop_info: LoopStop | None = None
    handover: HandoverNote | None = None


def _workspace_hash(sandbox: Sandbox) -> str:
    prune = (*PRUNED_DIRS, SAVED_OUTPUT_DIR)
    argv: list[str] = ["find", ".", "("]
    for idx, name in enumerate(prune):
        if idx > 0:
            argv.append("-o")
        argv.extend(("-name", name))
    argv.extend((")", "-prune", "-o", "-type", "f", "-exec", "sha256sum", "{}", "+"))
    res = sandbox.exec(Command(argv=tuple(argv), output_cap_bytes=_WS_HASH_CAP_BYTES))
    if isinstance(res, InfrastructureError) or isinstance(res, LimitHit):
        return "ws-unknown"
    return hashlib.sha256(res.stdout.encode("utf-8", errors="replace")).hexdigest()[:16]


@dataclass
class SessionGuard:
    """Monitors one session for loops, turn cap, and prompt-token cap."""

    runner: AgentRunner | None
    sandbox: Sandbox
    detector: LoopDetector = field(default_factory=LoopDetector)
    stop_info: LoopStop | None = None
    turns: int = 0
    prompt_tokens: int = 0

    def trigger(self, stop: LoopStop) -> None:
        if self.stop_info is None:
            self.stop_info = stop
            if self.runner is not None:
                self.runner.stop()

    def record_action(self, tool: str, args: Mapping[str, Any], result: ToolResult) -> None:
        ws_hash = _workspace_hash(self.sandbox)
        sig = result_signature(result.ok, result.text)
        stop = self.detector.record(tool, args, ws_hash, sig)
        if stop is not None:
            self.trigger(stop)

    def observe_event(self, event: SessionEvent) -> None:
        if event.kind == "tool_use":
            self.turns += 1
            stop = self.detector.record_turn(self.turns)
            if stop is not None:
                self.trigger(stop)
        elif event.kind == "usage":
            raw_pt = event.data.get("prompt_tokens", "")
            if raw_pt.isdigit():
                self.prompt_tokens = max(self.prompt_tokens, int(raw_pt))
                stop = self.detector.record_prompt_tokens(self.prompt_tokens)
                if stop is not None:
                    self.trigger(stop)


def guard_tools(tools: Sequence[ToolDef], guard: SessionGuard) -> tuple[ToolDef, ...]:
    """Wrap `ToolDef` handlers so every call feeds `guard` and stops loops."""
    wrapped: list[ToolDef] = []
    for tdef in tools:

        def _make_handler(td: ToolDef) -> ToolDef:
            def handler(args: Mapping[str, Any]) -> ToolResult:
                if guard.stop_info is not None:
                    return ToolResult(False, f"session stopped: {guard.stop_info.detail}")
                res = td.call(args)
                guard.record_action(td.name, args, res)
                if guard.stop_info is not None:
                    return ToolResult(False, f"loop detected: {guard.stop_info.detail}")
                return res

            return ToolDef(
                name=td.name,
                description=td.description,
                input_schema=td.input_schema,
                handler=handler,
            )

        wrapped.append(_make_handler(tdef))
    return tuple(wrapped)


def run_guarded_session(
    store: Store,
    runner: AgentRunner | None,
    sandbox: Sandbox,
    run_id: RunId,
    task_id: TaskId,
    spec: SessionSpec,
    config: LimitConfig,
    *,
    tools: Sequence[ToolDef] | None = None,
    runner_factory: Callable[[tuple[ToolDef, ...]], AgentRunner] | None = None,
    criteria: Sequence[str] = (),
    changed_files: Sequence[str] = (),
    last_failure: str = "",
    max_turns: int = MAX_SESSION_TURNS,
    max_prompt_tokens: int = MAX_PROMPT_TOKENS,
    clock: Clock = _default_clock,
    on_event: Listener | None = None,
) -> GuardedSessionOutcome:
    """Run one session with S2.2 limits and S2.4 loop/turn/token supervision."""
    guard = SessionGuard(
        runner=runner,
        sandbox=sandbox,
        detector=LoopDetector(max_turns=max_turns, max_prompt_tokens=max_prompt_tokens),
    )
    if runner_factory is not None:
        base_tools = (
            tuple(tools)
            if tools is not None
            else build_working_tools(ToolContext(sandbox=sandbox, signals=SessionSignals()))
        )
        guarded = guard_tools(base_tools, guard)
        active_runner = runner_factory(guarded)
        guard.runner = active_runner
    elif runner is not None:
        active_runner = runner
    else:
        raise ValueError("run_guarded_session requires either runner or runner_factory")
    texts: list[str] = []

    def handle_event(event: SessionEvent) -> None:
        if event.kind == "text":
            txt = event.data.get("text", "").strip()
            if txt:
                texts.append(txt)
        guard.observe_event(event)
        if on_event is not None:
            on_event(event)

    outcome = run_limited_session(
        store,
        active_runner,
        run_id,
        task_id,
        spec,
        config,
        clock=clock,
        on_event=handle_event,
    )
    if isinstance(outcome, SessionBlocked):
        return GuardedSessionOutcome(SessionRunState.BLOCKED, outcome)

    stop = guard.stop_info
    if stop is None:
        return GuardedSessionOutcome(SessionRunState.COMPLETED, outcome)

    summary = texts[-1] if texts else ""
    handover: HandoverNote | None = None
    record = store.load_run(run_id)
    if stop.reason is LoopReason.TOKEN_CAP:
        handover = build_handover_note(
            criteria=criteria,
            changed_files=changed_files,
            last_failure=last_failure,
            model_summary=summary,
        )
        store.append(
            [
                Event(
                    "session.handover",
                    {
                        "reason": stop.reason.value,
                        "prompt_tokens": stop.count,
                        "note": handover.render(),
                    },
                )
            ],
            StateChange(run_id=run_id, expected_version=record.version),
        )
        return GuardedSessionOutcome(SessionRunState.TOKEN_CAP, outcome, stop, handover)

    event_kind = (
        "session.turn_cap" if stop.reason is LoopReason.TURN_CAP else "session.loop_detected"
    )
    store.append(
        [
            Event(
                event_kind,
                {"reason": stop.reason.value, "count": stop.count, "detail": stop.detail},
            )
        ],
        StateChange(run_id=run_id, expected_version=record.version),
    )
    state = (
        SessionRunState.TURN_CAP
        if stop.reason is LoopReason.TURN_CAP
        else SessionRunState.LOOP_STOPPED
    )
    return GuardedSessionOutcome(state, outcome, stop, handover)


def pause_session(
    store: Store,
    runner: AgentRunner,
    run_id: RunId,
    *,
    criteria: Sequence[str] = (),
    changed_files: Sequence[str] = (),
    last_failure: str = "",
    model_summary: str = "",
) -> HandoverNote:
    """Stop the active session and persist a resumable `PAUSED` state with handover facts."""
    runner.stop()
    note = build_handover_note(
        criteria=criteria,
        changed_files=changed_files,
        last_failure=last_failure,
        model_summary=model_summary,
    )
    record = store.load_run(run_id)
    paused = (
        apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.USER)
        if record.status.state is not RunState.PAUSED
        else None
    )
    store.append(
        [
            Event(
                "session.handover",
                {"reason": "user_pause", "note": note.render()},
            )
        ],
        StateChange(run_id=run_id, run=paused, expected_version=record.version),
    )
    return note


def resume_paused_session(store: Store, run_id: RunId) -> str | None:
    """Resume a `PAUSED` run and return the most recent persisted handover note, if any."""
    record = store.load_run(run_id)
    events = store.load_events(run_id)
    last_note: str | None = None
    for ev in events:
        if ev.kind == "session.handover":
            raw = ev.payload.get("note")
            if isinstance(raw, str):
                last_note = raw
    if record.status.state is RunState.PAUSED:
        if record.status.pause_reason is PauseReason.USAGE_LIMIT:
            raise ValueError(
                "USAGE_LIMIT pause requires resume_after_paid_usage_block() with a "
                "passing self_test"
            )
        resumed = apply_run(record.status, RunEvent.RESUME)
        store.append(
            [Event("run.resumed", {"auto": False})],
            StateChange(run_id=run_id, run=resumed, expected_version=record.version),
        )
    return last_note


def cancel_session(
    store: Store,
    runner: AgentRunner,
    run_id: RunId,
    *,
    changed_files: Sequence[str] = (),
) -> None:
    """Stop the active session and cancel the run without deleting or reverting workspace edits."""
    runner.stop()
    record = store.load_run(run_id)
    cancelled = apply_run(record.status, RunEvent.CANCEL)
    store.append(
        [
            Event(
                "session.cancelled",
                {"changed_files": ", ".join(changed_files)},
            )
        ],
        StateChange(run_id=run_id, run=cancelled, expected_version=record.version),
    )


__all__ = [
    "GuardedSessionOutcome",
    "SessionGuard",
    "SessionRunState",
    "cancel_session",
    "guard_tools",
    "pause_session",
    "resume_paused_session",
    "run_guarded_session",
]
