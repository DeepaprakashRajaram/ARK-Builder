"""The research stage: session at three depths, the user's own files, the decision (S4.2).

PRD FR-43 and FR-44; ARCHITECTURE §5.2; ADR-016.

- **Skipped:** the run moves on and later stages say research was skipped.
- **User's files, no check:** the files are the research input as they are.
- **User's files, checked:** a short session (quick depth) checks their links
  and fills gaps, writing a normal brief.
- **Research:** a lead session with web search writes a brief at the chosen
  depth. The depth limit is a task limit, and the session cap leaves one
  turn's margin under it, so the limit itself is not passed.

A brief that is doubtful or says the job is already solved waits for the
user: continue, change (research again with the user's note) or stop. The
decision is an approval bound to the hash of the brief ARK rendered, so
nothing the model wrote can make or change it (SEC-09).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from ark.agent.research import (
    PageReads,
    ResearchSubmissions,
    build_read_page_tool,
    build_submit_research_tool,
    research_prompt,
)
from ark.agent.roles import SessionKind, role_config
from ark.agent.skill_tools import SkillLoads, build_skill_tools, render_skills_section
from ark.agent.tools import ToolDef
from ark.app.intake import StageDeps, intake_facts
from ark.app.limits import SessionCompleted, run_limited_session
from ark.app.skills import demote_to_on_demand, session_skills
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.errors import IllegalTransition, StaleState
from ark.domain.ids import ApprovalId, RunId, StateVersion, TaskId
from ark.domain.intake import ResearchDepth, ResearchFile
from ark.domain.limits import LimitConfig
from ark.domain.research import (
    DEPTH_MAX_TURNS,
    brief_to_json,
    depth_limit_micropoints,
    depth_session_cap,
    links_in_text,
    needs_decision,
    render_brief,
)
from ark.domain.run import RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.skills import (
    MAX_ASSIGNED,
    PROMPT_TOKEN_CAP,
    SkillAssignment,
    SkillOrigin,
    SkillPick,
    assign_skills,
    eligible_skills,
    estimate_tokens,
)
from ark.domain.values import (
    ApprovalRecord,
    Capped,
    Event,
    Finished,
    Role,
    SessionEvent,
    SessionSpec,
    Stage,
    StateChange,
)

BRIEF_DOC = "RESEARCH_BRIEF.md"
#: FR-43: the user-file check is short; it runs at quick depth.
CHECK_DEPTH = ResearchDepth.QUICK


class ResearchStatus(StrEnum):
    CONTINUED = "continued"  # moved on to the spec
    NEEDS_DECISION = "needs_decision"  # waiting for continue, change or stop
    DECLINED = "declined"  # the user stopped the project
    RETRY = "retry"  # no brief yet; the user can research again or skip
    STOPPED = "stopped"  # the session did not finish (limit, plan, provider); run paused


@dataclass(frozen=True)
class ResearchOutcome:
    status: ResearchStatus
    detail: str = ""
    approval_id: ApprovalId | None = None


def _require_research(deps: StageDeps, run_id: RunId) -> None:
    state = deps.store.load_run(run_id).status.state
    if state is not RunState.RESEARCH:
        raise IllegalTransition("run", state, RunEvent.RESEARCH_CONTINUE, "not in Research")


def _append(
    deps: StageDeps, run_id: RunId, events: Sequence[Event], event: RunEvent | None
) -> None:
    record = deps.store.load_run(run_id)
    status = apply_run(record.status, event) if event is not None else None
    deps.store.append(
        events, StateChange(run_id=run_id, run=status, expected_version=record.version)
    )


def _research_approval(deps: StageDeps, run_id: RunId) -> ApprovalRecord | None:
    found = [a for a in deps.store.list_approvals(run_id) if a.kind is ApprovalKind.RESEARCH]
    return found[-1] if found else None


def pending_decision(deps: StageDeps, run_id: RunId) -> ApprovalRecord | None:
    """The research approval waiting for the user, if any."""
    approval = _research_approval(deps, run_id)
    return approval if approval is not None and approval.decision is None else None


def run_research(deps: StageDeps, run_id: RunId) -> ResearchOutcome:
    """Do the research step the user chose at intake (FR-43)."""
    _require_research(deps, run_id)
    settled = settle_research_decision(deps, run_id)
    if settled is not None and settled.status is not ResearchStatus.RETRY:
        return settled
    waiting = pending_decision(deps, run_id)
    if waiting is not None:
        return ResearchOutcome(
            ResearchStatus.NEEDS_DECISION, "waiting for the user", waiting.approval_id
        )
    events = deps.store.load_events(run_id)
    facts = intake_facts(events)
    notes = [
        str(e.payload.get("note") or "") for e in events if e.kind == "research.change_requested"
    ]
    if facts.research_files and not facts.check_research_files and not notes:
        names = ", ".join(f.name for f in facts.research_files)
        _append(
            deps,
            run_id,
            [Event("research.user_files", {"files": names})],
            RunEvent.RESEARCH_CONTINUE,
        )
        return ResearchOutcome(
            ResearchStatus.CONTINUED, "the user's research files are used as they are"
        )
    if facts.depth is ResearchDepth.SKIP and not facts.research_files and not notes:
        _append(
            deps,
            run_id,
            [Event("research.skipped", {"reason": "the user chose to skip research"})],
            RunEvent.RESEARCH_CONTINUE,
        )
        return ResearchOutcome(ResearchStatus.CONTINUED, "research skipped")
    checking = bool(facts.research_files)
    depth = CHECK_DEPTH if checking or facts.depth is ResearchDepth.SKIP else facts.depth
    return _research_session(deps, run_id, depth, facts.research_files, checking, notes)


def _research_session(
    deps: StageDeps,
    run_id: RunId,
    depth: ResearchDepth,
    files: Sequence[ResearchFile],
    checking: bool,
    notes: Sequence[str],
) -> ResearchOutcome:
    events = deps.store.load_events(run_id)
    facts = intake_facts(events)
    if facts.scope is None or facts.answers_text is None:
        raise IllegalTransition(
            "run", RunState.RESEARCH, RunEvent.RESEARCH_CONTINUE, "intake is incomplete"
        )
    number = 1 + sum(1 for e in events if e.kind == "research.started")
    task_id = TaskId(f"research-{number}")
    today = deps.clock().date()
    answers = facts.answers_text
    if any(notes):
        answers += "\n\nAfter an earlier research brief the user asked for changes:\n" + "\n".join(
            f"- {n}" for n in notes if n
        )
    seen: list[str] = [u for f in files for u in links_in_text(f.text)]
    record = ResearchSubmissions()
    reads = PageReads()
    reader = deps.page_reader
    file_links = tuple(seen)

    def read_links() -> tuple[str, ...]:
        return (*file_links, *reads.read_links())

    submit = build_submit_research_tool(
        lambda: tuple(seen), record, read_links if reader is not None else None
    )
    read_tools = (build_read_page_tool(reader.read, reads),) if reader is not None else ()

    def build_prompt(skills_section: str) -> str:
        return research_prompt(
            brief=facts.brief,
            answers=answers,
            scope=deps.scope,
            kind=facts.scope.kind if facts.scope is not None else "",
            language=facts.scope.language if facts.scope is not None else "",
            depth=depth,
            today=today,
            skills_section=skills_section,
            user_files=files,
            checking_user_files=checking,
            can_read_pages=reader is not None,
        )

    prompt, skill_tools, loads, skill_names = prepare_stage_skills(
        deps, run_id, task_id, facts.scope.language, build_prompt
    )
    tools: tuple[ToolDef, ...] = (submit, *read_tools, *skill_tools)
    spec = SessionSpec(
        model=deps.models.lead,
        role=Role.LEAD,
        prompt=prompt,
        tools=tuple(t.name for t in tools),
        max_turns=DEPTH_MAX_TURNS[depth],
        point_cap_micropoints=depth_session_cap(depth),
        effort=role_config(SessionKind.RESEARCH).effort,
        web_search=True,
    )
    limits = LimitConfig(
        run_limit_micropoints=deps.run_limit_micropoints,
        task_limit_micropoints=depth_limit_micropoints(depth),
        session_cap_micropoints=depth_session_cap(depth),
    )
    searches = 0

    def on_event(ev: SessionEvent) -> None:
        nonlocal searches
        if ev.kind == "search_results":
            searches += 1
            seen.extend(u for u in ev.data.get("urls", "").split("\n") if u)

    _append(
        deps,
        run_id,
        [
            Event(
                "research.started",
                {
                    "round": number,
                    "task_id": task_id,
                    "depth": depth.value,
                    "checking_user_files": checking,
                    "limit_micropoints": depth_limit_micropoints(depth),
                    "cap_micropoints": depth_session_cap(depth),
                    "skills": ",".join(skill_names) or None,
                },
            )
        ],
        None,
    )
    outcome = run_limited_session(
        deps.store,
        deps.runner_factory(tools),
        run_id,
        task_id,
        spec,
        limits,
        clock=deps.clock,
        on_event=on_event,
    )
    record_loads(deps, run_id, task_id, loads)
    _record_reads(deps, run_id, task_id, reads)
    summary: dict[str, str | int | bool | None] = {
        "round": number,
        "task_id": task_id,
        "searches": searches,
        "pages_read": sum(1 for r in reads.reads if r.ok),
        "pages_refused": sum(1 for r in reads.reads if not r.ok),
        "links_seen": len(set(seen)),
        "rejected_submissions": len(record.rejected),
    }
    if record.accepted is None:
        return _no_brief(deps, run_id, outcome, record, summary)
    brief = record.accepted
    opened = read_links() if reader is not None else None
    markdown = render_brief(brief, read_on=today, depth=depth, opened=opened)
    payload: dict[str, str | int | bool | None] = {
        **summary,
        "depth": depth.value,
        "read_on": today.isoformat(),
        "verdict": brief.verdict.value,
        "links": len(brief.links()),
        "facts": len(brief.facts()),
        "brief": brief_to_json(brief),
        "markdown": markdown,
    }
    if not needs_decision(brief):
        _append(deps, run_id, [Event("research.brief", payload)], RunEvent.RESEARCH_CONTINUE)
        return ResearchOutcome(ResearchStatus.CONTINUED, "the brief is feasible")
    approval_id = ApprovalId(f"appr-{uuid.uuid4().hex[:12]}")
    deps.store.add_approval(
        approval_id,
        run_id,
        ApprovalKind.RESEARCH,
        f"Research verdict: {brief.verdict.value} (continue, change or stop)",
        markdown,
        content_hash(ApprovalKind.RESEARCH, {BRIEF_DOC: markdown}),
    )
    payload["approval_id"] = approval_id
    _append(deps, run_id, [Event("research.brief", payload)], None)
    return ResearchOutcome(ResearchStatus.NEEDS_DECISION, brief.verdict_reason, approval_id)


def _no_brief(
    deps: StageDeps,
    run_id: RunId,
    outcome: object,
    record: ResearchSubmissions,
    summary: dict[str, str | int | bool | None],
) -> ResearchOutcome:
    finished = isinstance(outcome, SessionCompleted) and isinstance(
        outcome.result, Finished | Capped
    )
    if not isinstance(outcome, SessionCompleted):
        why = "a usage limit stopped the session from starting"
    elif isinstance(outcome.result, Capped):
        why = "the session reached its depth limit before a brief passed ARK's checks"
    elif isinstance(outcome.result, Finished):
        why = "the session ended without a brief that passed ARK's checks"
    else:
        why = f"the session did not finish ({type(outcome.result).__name__})"
    problems = "; ".join(record.rejected[-1])[:2000] if record.rejected else None
    _append(
        deps,
        run_id,
        [Event("research.failed", {**summary, "reason": why, "problems": problems})],
        None,
    )
    return ResearchOutcome(ResearchStatus.RETRY if finished else ResearchStatus.STOPPED, why)


def research_assignment(
    deps: StageDeps, project: str, stack: str, stage: Stage = Stage.RESEARCH
) -> SkillAssignment:
    """Skills for the research session: the user's enabled research skills (FR-49).

    There is no lead before research to rank them, so code ranks them: required
    first, then ARK's built-in research method, then the rest by name, up to
    seven. The user decides which are enabled.
    """
    if deps.skill_library is None:
        return SkillAssignment()
    eligible = eligible_skills(
        deps.skill_library.cards(),
        deps.skill_library.settings(),
        project=project,
        stage=stage,
        stack=stack,
    )
    optional = sorted(
        (e for e in eligible if not e.required),
        key=lambda e: (e.card.origin is not SkillOrigin.BUILTIN, e.card.name),
    )
    room = MAX_ASSIGNED - sum(1 for e in eligible if e.required)
    picks = [SkillPick(e.card.name, f"enabled for {stage.value}") for e in optional[: max(room, 0)]]
    return assign_skills(picks, eligible, tiny=False)


def prepare_stage_skills(
    deps: StageDeps,
    run_id: RunId,
    task_id: TaskId,
    stack: str,
    build_prompt: Callable[[str], str],
    stage: Stage = Stage.RESEARCH,
) -> tuple[str, tuple[ToolDef, ...], SkillLoads, tuple[str, ...]]:
    """Load the stage's enabled skills, render them, keep the prompt under its cap."""
    loads = SkillLoads()
    project = str(deps.store.load_run(run_id).project_id)
    assignment = research_assignment(deps, project, stack, stage)
    if not assignment.names or deps.skill_library is None:
        return build_prompt(""), (), loads, ()
    assembled = session_skills(deps.skill_library, assignment)
    skills = assembled.skills
    prompt = build_prompt(render_skills_section(skills))
    demoted = False
    if estimate_tokens(prompt) > PROMPT_TOKEN_CAP and any(s.full for s in skills):
        skills = demote_to_on_demand(skills)
        prompt = build_prompt(render_skills_section(skills))
        demoted = True
    _append(
        deps,
        run_id,
        [
            Event(
                "skill.assigned",
                {
                    "task_id": task_id,
                    "skills": ",".join(s.name for s in skills),
                    "full": ",".join(s.name for s in skills if s.full),
                    "refused": ",".join(assembled.refused) or None,
                    "prompt_tokens": estimate_tokens(prompt),
                    "demoted": demoted,
                },
            )
        ],
        None,
    )
    tools = tuple(build_skill_tools(skills, loads)) if skills else ()
    return prompt, tools, loads, tuple(s.name for s in skills)


def _record_reads(deps: StageDeps, run_id: RunId, task_id: TaskId, reads: PageReads) -> None:
    """Every page request the session made, read or refused (NFR-12)."""
    if not reads.reads:
        return
    _append(
        deps,
        run_id,
        [
            Event(
                "research.page_read",
                {
                    "task_id": task_id,
                    "url": r.url,
                    "final_url": r.final_url if r.final_url != r.url else None,
                    "ok": r.ok,
                    "reason": r.reason or None,
                    "chars": r.chars,
                    "tls_verified": r.tls_verified,
                },
            )
            for r in reads.reads
        ],
        None,
    )


def record_loads(deps: StageDeps, run_id: RunId, task_id: TaskId, loads: SkillLoads) -> None:
    if not loads.loaded and not loads.files_read:
        return
    _append(
        deps,
        run_id,
        [
            Event(
                "skill.loaded",
                {
                    "task_id": task_id,
                    "skills": ",".join(dict.fromkeys(loads.loaded)),
                    "files": ",".join(f"{n}/{p}" for n, p in loads.files_read) or None,
                },
            )
        ],
        None,
    )


# ------------------------------------------------------------------ the decision (FR-44)


def settle_research_decision(deps: StageDeps, run_id: RunId) -> ResearchOutcome | None:
    """Apply the user's recorded decision on a brief, once; None if there is none to apply.

    The decision is read from the approval record, never from model text. It
    is applied in its own step, so a crash after the store recorded the
    decision is finished by the next call.
    """
    approval = _research_approval(deps, run_id)
    if approval is None or approval.decision is None:
        return None
    if deps.store.load_run(run_id).status.state is not RunState.RESEARCH:
        return None
    events = deps.store.load_events(run_id)
    if any(
        e.kind == "research.decided" and e.payload.get("approval_id") == approval.approval_id
        for e in events
    ):
        return None
    decided = Event(
        "research.decided",
        {"approval_id": approval.approval_id, "decision": approval.decision.value},
    )
    if approval.decision is Decision.APPROVE:
        _append(deps, run_id, [decided], RunEvent.RESEARCH_CONTINUE)
        return ResearchOutcome(ResearchStatus.CONTINUED, "the user chose to continue")
    if approval.decision is Decision.STOP:
        declined = Event("run.declined", {"reason": "the user stopped after research"})
        _append(deps, run_id, [decided, declined], RunEvent.RESEARCH_STOPPED)
        return ResearchOutcome(ResearchStatus.DECLINED, "the user stopped the project")
    change = Event("research.change_requested", {"note": approval.note})
    _append(deps, run_id, [decided, change], None)
    return ResearchOutcome(ResearchStatus.RETRY, "the user asked for changes")


def decide_research(
    deps: StageDeps,
    run_id: RunId,
    approval_id: ApprovalId,
    presented_hash: str,
    decision: Decision,
    *,
    expected_version: StateVersion,
    note: str = "",
) -> ResearchOutcome:
    """Record the user's choice on a doubtful brief, then apply it (FR-44)."""
    deps.store.decide_approval(
        approval_id,
        presented_hash,
        decision,
        run_id=run_id,
        expected_version=expected_version,
        note=note,
    )
    settled = settle_research_decision(deps, run_id)
    if settled is None:
        raise IllegalTransition(
            "run", RunState.RESEARCH, RunEvent.RESEARCH_CONTINUE, "nothing to apply"
        )
    return settled


def skip_research(deps: StageDeps, run_id: RunId, *, expected_version: StateVersion) -> None:
    """FR-43: skip research, for example after an attempt that found no brief."""
    record = deps.store.load_run(run_id)
    if record.version != expected_version:
        raise StaleState("the run changed since this page was shown")
    _require_research(deps, run_id)
    if pending_decision(deps, run_id) is not None:
        raise IllegalTransition(
            "run", RunState.RESEARCH, RunEvent.RESEARCH_CONTINUE, "a brief waits for a decision"
        )
    _append(
        deps,
        run_id,
        [Event("research.skipped", {"reason": "the user skipped research"})],
        RunEvent.RESEARCH_CONTINUE,
    )


def latest_brief(events: Sequence[Event]) -> tuple[str, str, date | None] | None:
    """The latest brief's verdict, Markdown and read date, if research wrote one."""
    for e in reversed(events):
        if e.kind == "research.brief":
            read_on = e.payload.get("read_on")
            day = date.fromisoformat(read_on) if isinstance(read_on, str) else None
            return (str(e.payload.get("verdict") or ""), str(e.payload.get("markdown") or ""), day)
    return None


__all__ = [
    "BRIEF_DOC",
    "CHECK_DEPTH",
    "ResearchOutcome",
    "ResearchStatus",
    "decide_research",
    "latest_brief",
    "pending_decision",
    "prepare_stage_skills",
    "record_loads",
    "research_assignment",
    "run_research",
    "settle_research_decision",
    "skip_research",
]
