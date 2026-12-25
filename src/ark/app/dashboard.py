"""Dashboard application service, single working slot, FIFO queue, and project management."""

from __future__ import annotations

import threading
import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from ark.app.attention import Attention, attention
from ark.app.build import retry_package_request, retry_tests, skip_task, unblock_task
from ark.app.build_stage import Wirings, resume_paused, wiring_for
from ark.app.direction import settle_direction
from ark.app.intake import StageDeps, answer_questions, create_project
from ark.app.plan import relimit_plan_gate, settle_plan
from ark.app.problems import Problem, latest_problem, problem_report, record_problem
from ark.app.reopen import reopen_project
from ark.app.repair import DisputeDecision, resolve_dispute
from ark.app.research import settle_research_decision, skip_research
from ark.app.skeleton import (
    AppContext,
    ScriptedAgent,
    UserResolution,
    build_recovery_facts,
    check_health,
    require_healthy,
    resume,
    rollback_to,
    start_scripted_run,
    status,
)
from ark.app.stages import StageView, is_intake_run, next_step, stage_view
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.errors import IllegalTransition, SlotBusy, StaleState
from ark.domain.ids import ApprovalId, CommitId, ProjectId, RefName, RunId, StateVersion, TaskId
from ark.domain.intake import IntakeError, NewProject
from ark.domain.ports import ProjectRepo, SandboxProvider, Store
from ark.domain.recovery import RecoveryAction, decide_recovery
from ark.domain.run import PauseReason, RunEvent, RunState, is_final
from ark.domain.run import apply as apply_run
from ark.domain.settings import LIMIT_KEYS, ProjectSettings, check_settings, settings_from
from ark.domain.values import (
    ApprovalRecord,
    Event,
    ForgetPreview,
    HealthReport,
    ProjectSummary,
    RepoInspection,
    RunRecord,
    StateChange,
)


class ConflictChoice(StrEnum):
    """Choice when starting/resuming while another project holds the working slot (FR-20)."""

    QUEUE = "queue"
    PAUSE_OTHER = "pause_other"


@dataclass(frozen=True)
class ActiveSlot:
    """The single project/run currently holding the working slot (ARCHITECTURE §5.3)."""

    project_id: ProjectId
    run_id: RunId


@dataclass(frozen=True)
class QueueEntry:
    """Read-only view of one queued start/resume request."""

    project_id: ProjectId
    run_id: RunId | None
    kind: Literal["start", "resume"]


@dataclass(frozen=True)
class _QueuedWork:
    project_id: ProjectId
    run_id: RunId | None
    kind: Literal["start", "resume"]
    script: ScriptedAgent
    user_choice: UserResolution | None = None
    expected_version: StateVersion | None = None


@dataclass(frozen=True)
class ActionState:
    """Visible button state for a project/run action (FR-38)."""

    name: str
    label: str
    enabled: bool
    disabled_reason: str = ""


@dataclass(frozen=True)
class ProjectOverview:
    """Read-only view for a project page in the dashboard (FR-38, FR-41, FR-42)."""

    project: ProjectSummary
    latest_run: RunRecord | None
    events: tuple[Event, ...]
    approvals: tuple[ApprovalRecord, ...]
    inspection: RepoInspection | None
    recovery: RecoveryAction | None
    rollback_targets: tuple[CommitId, ...]
    actions: Mapping[str, ActionState]
    is_running: bool
    active_slot: ActiveSlot | None = None
    queue_position: int | None = None
    stage: StageView | None = None  # intake and research, for runs that began with a brief
    #: B3: the models per role and the worker count the user chose.
    settings: ProjectSettings = field(default_factory=ProjectSettings)
    #: What the run is doing now, while a step runs in the background.
    working: Working | None = None
    #: What a paused run needs from the user, in plain words.
    attention: Attention = field(default_factory=lambda: Attention(False))
    #: The run's last problem, while nothing has happened since it, and its report.
    problem: Problem | None = None
    report: str = ""


@dataclass(frozen=True)
class Working:
    """A step running in the background, for the page's progress line."""

    doing: str  # the step, in words ("Plan the build")
    steps: int  # steps finished in this go
    started: str  # when this go began, ISO 8601 UTC
    step_started: str  # when the current step began
    until_needed: bool  # it goes on until the run needs the user
    stopping: bool  # the user asked it to stop after this step


@dataclass
class _Progress:
    doing: str
    started: str
    step_started: str
    until_needed: bool
    steps: int = 0
    stop: bool = False

    def view(self) -> Working:
        return Working(
            self.doing, self.steps, self.started, self.step_started, self.until_needed, self.stop
        )


#: The most steps one "until it needs me" go takes before it stops for a look.
AUTO_MAX_STEPS = 200
#: A step that wrote one of these stops the go: the user should see what failed.
_SETBACKS = frozenset(
    {
        "stage.error",
        "research.failed",
        "spec.failed",
        "design.failed",
        "plan.failed",
        "scaffold.failed",
        "scaffold.blocked",
        "acceptance.failed",
        "task.blocked",
    }
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _rollback_targets(
    events: Sequence[Event], current_tip: CommitId | None
) -> tuple[CommitId, ...]:
    seen: list[CommitId] = []
    for ev in events:
        if ev.kind in ("run.started", "task.done", "user_edits.kept"):
            raw = ev.payload.get("tip") or ev.payload.get("commit")
            if raw is not None:
                cid = CommitId(str(raw))
                if cid not in seen and cid != current_tip:
                    seen.append(cid)
    return tuple(reversed(seen))


def _compute_actions(
    latest_run: RunRecord | None,
    *,
    is_running: bool,
    rollback_targets: tuple[CommitId, ...],
) -> dict[str, ActionState]:
    if latest_run is None:
        return {
            "start": ActionState("start", "Start Scripted Run", True),
            "pause": ActionState("pause", "Pause", False, "No run has started yet."),
            "resume": ActionState("resume", "Resume", False, "No run has started yet."),
            "rollback": ActionState("rollback", "Roll Back", False, "No commits to roll back to."),
        }

    st = latest_run.status.state
    ended = is_final(st)
    can_start = ended and not is_running
    start_reason = (
        ""
        if can_start
        else ("A run is currently executing." if is_running else "Finish or cancel the active run.")
    )

    can_pause = not ended and st is not RunState.PAUSED
    pause_reason = (
        "" if can_pause else ("Run has already ended." if ended else "Run is already paused.")
    )

    can_resume = not ended and not is_running
    resume_reason = (
        "" if can_resume else ("Run has already ended." if ended else "Run is currently executing.")
    )

    can_rollback = bool(rollback_targets) and not is_running
    rollback_reason = (
        ""
        if can_rollback
        else (
            "Wait for the active step to finish."
            if is_running
            else "No earlier accepted commit to roll back to."
        )
    )
    return {
        "start": ActionState("start", "Start Scripted Run", can_start, start_reason),
        "pause": ActionState("pause", "Pause", can_pause, pause_reason),
        "resume": ActionState("resume", "Resume", can_resume, resume_reason),
        "rollback": ActionState("rollback", "Roll Back", can_rollback, rollback_reason),
    }


class DashboardService:
    """Thread-safe `app` service enforcing one working slot and FIFO queue (S1.7, S1.8)."""

    def __init__(
        self,
        *,
        store: Store,
        sandboxes: SandboxProvider,
        repo_factory: Callable[[Path], ProjectRepo],
        default_script: ScriptedAgent | None = None,
        stages: StageDeps | None = None,
        build: Wirings | None = None,
    ) -> None:
        self._store = store
        self._stages = stages
        self._build = build
        self._sandboxes = sandboxes
        self._repo_factory = repo_factory
        self._default_script = default_script or ScriptedAgent(
            build_files={"hello.txt": b"hello from dashboard\n"},
            verify_argv=("true",),
        )
        self._lock = threading.Lock()
        self._active_project: ProjectId | None = None
        self._active_run: RunId | None = None
        self._active_thread: threading.Thread | None = None
        self._active_sync = False
        self._queue: deque[_QueuedWork] = deque()
        self._suppress_auto_dispatch = 0
        self._shutting_down = False
        self._cond = threading.Condition()
        self._progress: dict[RunId, _Progress] = {}

    def _notify(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def wait_for_update(self, timeout_s: float = 1.0) -> None:
        """Wait for a state/event change or timeout (used by SSE stream)."""
        with self._cond:
            self._cond.wait(timeout=timeout_s)

    def _slot_locked(self) -> ActiveSlot | None:
        if self._active_sync or (
            self._active_thread is not None and self._active_thread.is_alive()
        ):
            if self._active_project is not None and self._active_run is not None:
                return ActiveSlot(self._active_project, self._active_run)
        self._active_project = None
        self._active_run = None
        self._active_thread = None
        self._active_sync = False
        return None

    def active_slot(self) -> ActiveSlot | None:
        with self._lock:
            return self._slot_locked()

    def queue_snapshot(self) -> tuple[QueueEntry, ...]:
        with self._lock:
            return tuple(QueueEntry(w.project_id, w.run_id, w.kind) for w in self._queue)

    def health_check(self) -> HealthReport:
        return check_health(self._sandboxes)

    def list_projects(self) -> Sequence[ProjectSummary]:
        return self._store.list_projects()

    def load_run(self, run_id: RunId) -> RunRecord:
        return self._store.load_run(run_id)

    def load_events(self, run_id: RunId) -> Sequence[Event]:
        return self._store.load_events(run_id)

    def _get_project(self, project_id: ProjectId) -> ProjectSummary:
        for proj in self._store.list_projects():
            if proj.project_id == project_id:
                return proj
        raise KeyError(f"unknown project: {project_id}")

    def is_running(self, project_id: ProjectId) -> bool:
        slot = self.active_slot()
        return slot is not None and slot.project_id == project_id

    def _queue_position(self, project_id: ProjectId) -> int | None:
        with self._lock:
            for idx, item in enumerate(self._queue, start=1):
                if item.project_id == project_id:
                    return idx
        return None

    def project_overview(self, project_id: ProjectId) -> ProjectOverview:
        overview = self._project_overview(project_id)
        stored = self._store.project_settings(project_id)
        return dataclass_replace(overview, settings=settings_from(stored))

    def project_settings(self, project_id: ProjectId) -> ProjectSettings:
        self._get_project(project_id)
        return settings_from(self._store.project_settings(project_id))

    def set_project_settings(
        self, project_id: ProjectId, values: Mapping[str, str]
    ) -> ProjectSettings:
        """Store the models per role, the worker count and the limits; the next session uses them.

        A run whose plan waits at the gate is shown the new limits at once (B3).
        """
        self._get_project(project_id)
        stored = self._store.project_settings(project_id)
        # A limit left out keeps the one stored; only limits the user set are stored.
        merged = dict(values)
        for key, *_ in LIMIT_KEYS:
            if not merged.get(key, "").strip() and key in stored:
                merged[key] = stored[key]
        chosen, problems = check_settings(merged)
        if chosen is None:
            raise ValueError("; ".join(problems))
        before = settings_from(stored)
        limit_names = {key for key, *_ in LIMIT_KEYS}
        self._store.set_project_settings(
            project_id,
            {
                k: v
                for k, v in chosen.values().items()
                if k not in limit_names or merged.get(k, "").strip()
            },
        )
        limits_changed = (before.run_limit, before.task_limit) != (
            chosen.run_limit,
            chosen.task_limit,
        )
        runs = self._store.list_runs(project_id)
        if limits_changed and runs and self._stages is not None:
            # A plan waiting at the gate is shown again with the new limits (no model call).
            with self._lock:
                busy = self._active_run == runs[0].run_id
            if not busy:
                relimit_plan_gate(self._stages, runs[0].run_id)
        self._notify()
        return chosen

    def reopen_project(self, project_id: ProjectId, brief: str) -> RunId:
        """B6 (FR-51): a finished project's latest run gets a new brief and goes back to Spec."""
        self._get_project(project_id)
        runs = self._store.list_runs(project_id)
        if not runs:
            raise ValueError("this project has no run to reopen")
        run_id = runs[0].run_id
        reopen_project(self._store, run_id, brief)
        self._notify()
        return run_id

    def _project_overview(self, project_id: ProjectId) -> ProjectOverview:
        project = self._get_project(project_id)
        runs = self._store.list_runs(project_id)
        latest = runs[0] if runs else None
        slot = self.active_slot()
        running = slot is not None and slot.project_id == project_id
        qpos = self._queue_position(project_id)
        if latest is None:
            return ProjectOverview(
                project=project,
                latest_run=None,
                events=(),
                approvals=(),
                inspection=None,
                recovery=None,
                rollback_targets=(),
                actions=_compute_actions(None, is_running=running, rollback_targets=()),
                is_running=running,
                active_slot=slot,
                queue_position=qpos,
            )

        events = tuple(self._store.load_events(latest.run_id))
        approvals = tuple(self._store.list_approvals(latest.run_id))
        if is_intake_run(events) and not any(e.kind == "run.started" for e in events):
            # Before the scaffold there is no repository to inspect or roll back.
            return ProjectOverview(
                project=project,
                latest_run=latest,
                events=events,
                approvals=approvals,
                inspection=None,
                recovery=None,
                rollback_targets=(),
                actions=_compute_actions(latest, is_running=running, rollback_targets=()),
                is_running=running,
                active_slot=slot,
                queue_position=qpos,
                stage=stage_view(latest, events, approvals),
                working=self._working(latest.run_id),
                attention=attention(latest, events),
                problem=latest_problem(events),
                report=problem_report(
                    latest_problem(events), record=latest, events=events, where="project page"
                ),
            )
        proj_dir = Path(project.path)
        if not proj_dir.is_dir():
            facts = build_recovery_facts(events, project_dir_exists=False, inspection=None)
            return ProjectOverview(
                project=project,
                latest_run=latest,
                events=events,
                approvals=approvals,
                inspection=None,
                recovery=decide_recovery(facts),
                rollback_targets=(),
                actions=_compute_actions(latest, is_running=running, rollback_targets=()),
                is_running=running,
                active_slot=slot,
                queue_position=qpos,
            )
        ctx = self._ctx(proj_dir)
        st = status(ctx, latest.run_id)
        cur_tip = st.inspection.tip if st.inspection is not None else None
        targets = _rollback_targets(events, cur_tip)
        return ProjectOverview(
            project=project,
            latest_run=latest,
            events=events,
            approvals=approvals,
            inspection=st.inspection,
            recovery=st.recovery,
            rollback_targets=targets,
            actions=_compute_actions(latest, is_running=running, rollback_targets=targets),
            is_running=running,
            active_slot=slot,
            queue_position=qpos,
        )

    def _ctx(self, project_dir: Path) -> AppContext:
        return AppContext(
            store=self._store,
            sandboxes=self._sandboxes,
            repo=self._repo_factory(project_dir),
            project_dir=project_dir,
        )

    def _spawn_worker_locked(self, work: _QueuedWork) -> RunId:
        project = self._get_project(work.project_id)
        if work.kind == "start":
            run_id = work.run_id or RunId(f"run-{uuid.uuid4().hex[:12]}")
            task_id = TaskId("task-1")

            def _do_start() -> None:
                try:
                    start_scripted_run(
                        self._ctx(Path(project.path)),
                        work.project_id,
                        run_id,
                        task_id,
                        work.script,
                    )
                finally:
                    self._on_worker_exit()

            thread = threading.Thread(target=_do_start, daemon=True, name=f"ark-{run_id}")
        else:
            if work.run_id is None:
                raise ValueError("queued resume missing run_id")
            run_id = work.run_id

            def _do_resume() -> None:
                try:
                    resume(
                        self._ctx(Path(project.path)),
                        run_id,
                        work.script,
                        user_choice=work.user_choice,
                    )
                finally:
                    self._on_worker_exit()

            thread = threading.Thread(target=_do_resume, daemon=True, name=f"ark-resume-{run_id}")

        self._active_project = work.project_id
        self._active_run = run_id
        self._active_thread = thread
        thread.start()
        return run_id

    def _on_worker_exit(self) -> None:
        with self._lock:
            self._active_project = None
            self._active_run = None
            self._active_thread = None
            self._active_sync = False
            while not self._shutting_down and self._suppress_auto_dispatch == 0 and self._queue:
                nxt = self._queue.popleft()
                try:
                    self._spawn_worker_locked(nxt)
                    break
                except (KeyError, ValueError):
                    continue
        self._notify()

    def _pause_and_wait_for_slot(self, slot: ActiveSlot) -> None:
        try:
            rec = self._store.load_run(slot.run_id)
            if not is_final(rec.status.state) and rec.status.state is not RunState.PAUSED:
                self.pause_run(slot.run_id, expected_version=rec.version, reason=PauseReason.USER)
        except (IllegalTransition, StaleState):
            pass
        with self._lock:
            thread = self._active_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=10.0)

    def start_run(
        self,
        project_id: ProjectId,
        *,
        script: ScriptedAgent | None = None,
        on_busy: ConflictChoice | None = None,
        wait: bool = False,
    ) -> RunId:
        """Start a scripted run for `project_id`, enforcing the single working slot (FR-20)."""
        require_healthy(self._sandboxes)
        project = self._get_project(project_id)
        if not Path(project.path).is_dir():
            raise ValueError(f"project directory is missing: {project.path}")
        eff_script = script or self._default_script

        with self._lock:
            slot = self._slot_locked()
            if slot is not None:
                if slot.project_id == project_id:
                    raise StaleState(f"project {project_id!r} already has an active run")
                if on_busy is ConflictChoice.QUEUE:
                    if any(w.project_id == project_id for w in self._queue):
                        raise StaleState(f"project {project_id!r} is already queued")
                    runs = self._store.list_runs(project_id)
                    if runs and not is_final(runs[0].status.state):
                        raise StaleState(f"project {project_id!r} already has an unfinished run")
                    queued_rid = RunId(f"run-{uuid.uuid4().hex[:12]}")
                    self._queue.append(
                        _QueuedWork(
                            project_id=project_id,
                            run_id=queued_rid,
                            kind="start",
                            script=eff_script,
                        )
                    )
                    self._notify()
                    return queued_rid
                if on_busy is None:
                    raise SlotBusy(slot.project_id, slot.run_id)
                # ConflictChoice.PAUSE_OTHER: suppress auto-dispatch while pausing current owner.
                self._suppress_auto_dispatch += 1
                to_pause = slot
            else:
                to_pause = None

        try:
            if to_pause is not None:
                self._pause_and_wait_for_slot(to_pause)

            run_sync = False
            with self._lock:
                slot_now = self._slot_locked()
                if slot_now is not None:
                    raise SlotBusy(slot_now.project_id, slot_now.run_id)
                runs = self._store.list_runs(project_id)
                if runs and not is_final(runs[0].status.state):
                    raise StaleState(f"project {project_id!r} already has an unfinished run")
                run_id = RunId(f"run-{uuid.uuid4().hex[:12]}")
                task_id = TaskId("task-1")

                if wait:
                    self._active_project = project_id
                    self._active_run = run_id
                    self._active_sync = True
                    run_sync = True
                else:
                    work = _QueuedWork(
                        project_id=project_id,
                        run_id=run_id,
                        kind="start",
                        script=eff_script,
                    )
                    self._spawn_worker_locked(work)

            if run_sync:
                try:
                    start_scripted_run(
                        self._ctx(Path(project.path)),
                        project_id,
                        run_id,
                        task_id,
                        eff_script,
                    )
                finally:
                    self._on_worker_exit()
                return run_id
        finally:
            if to_pause is not None:
                with self._lock:
                    self._suppress_auto_dispatch -= 1
                    if (
                        self._suppress_auto_dispatch == 0
                        and self._slot_locked() is None
                        and not self._shutting_down
                        and self._queue
                    ):
                        self._spawn_worker_locked(self._queue.popleft())
        self._notify()
        return run_id

    def pause_run(
        self,
        run_id: RunId,
        *,
        expected_version: StateVersion,
        reason: PauseReason = PauseReason.USER,
    ) -> RunRecord:
        record = self._store.load_run(run_id)
        if record.version != expected_version:
            raise StaleState(f"expected version {expected_version}, got {record.version}")
        paused = apply_run(record.status, RunEvent.PAUSE, reason=reason)
        self._store.append(
            [Event("run.paused", {"reason": reason.value})],
            StateChange(run_id=run_id, run=paused, expected_version=expected_version),
        )
        self._notify()
        return self._store.load_run(run_id)

    def resume_run(
        self,
        run_id: RunId,
        *,
        expected_version: StateVersion,
        user_choice: UserResolution | None = None,
        script: ScriptedAgent | None = None,
        on_busy: ConflictChoice | None = None,
        wait: bool = False,
    ) -> RunRecord:
        record = self._store.load_run(run_id)
        if record.version != expected_version:
            raise StaleState(f"expected version {expected_version}, got {record.version}")
        project = self._get_project(record.project_id)
        eff_script = script or self._default_script

        with self._lock:
            slot = self._slot_locked()
            if slot is not None:
                if slot.project_id == record.project_id:
                    raise StaleState(f"project {record.project_id!r} already has an active run")
                if on_busy is ConflictChoice.QUEUE:
                    if any(w.project_id == record.project_id for w in self._queue):
                        raise StaleState(f"project {record.project_id!r} is already queued")
                    self._queue.append(
                        _QueuedWork(
                            project_id=record.project_id,
                            run_id=run_id,
                            kind="resume",
                            script=eff_script,
                            user_choice=user_choice,
                            expected_version=expected_version,
                        )
                    )
                    self._notify()
                    return record
                if on_busy is None:
                    raise SlotBusy(slot.project_id, slot.run_id)
                self._suppress_auto_dispatch += 1
                to_pause = slot
            else:
                to_pause = None

        try:
            if to_pause is not None:
                self._pause_and_wait_for_slot(to_pause)

            run_sync = False
            with self._lock:
                slot_now = self._slot_locked()
                if slot_now is not None:
                    raise SlotBusy(slot_now.project_id, slot_now.run_id)

                if wait:
                    self._active_project = record.project_id
                    self._active_run = run_id
                    self._active_sync = True
                    run_sync = True
                else:
                    work = _QueuedWork(
                        project_id=record.project_id,
                        run_id=run_id,
                        kind="resume",
                        script=eff_script,
                        user_choice=user_choice,
                        expected_version=expected_version,
                    )
                    self._spawn_worker_locked(work)

            if run_sync:
                try:
                    resume(
                        self._ctx(Path(project.path)),
                        run_id,
                        eff_script,
                        user_choice=user_choice,
                    )
                finally:
                    self._on_worker_exit()
                return self._store.load_run(run_id)
        finally:
            if to_pause is not None:
                with self._lock:
                    self._suppress_auto_dispatch -= 1
                    if (
                        self._suppress_auto_dispatch == 0
                        and self._slot_locked() is None
                        and not self._shutting_down
                        and self._queue
                    ):
                        self._spawn_worker_locked(self._queue.popleft())
        self._notify()
        return self._store.load_run(run_id)

    def rollback_run(
        self,
        run_id: RunId,
        to_commit: CommitId,
        *,
        expected_version: StateVersion,
    ) -> RefName:
        record = self._store.load_run(run_id)
        if self.is_running(record.project_id):
            raise StaleState("cannot roll back while a step is actively running")
        project = self._get_project(record.project_id)
        saved_ref = rollback_to(
            self._ctx(Path(project.path)),
            run_id,
            to_commit,
            expected_version=expected_version,
        )
        self._notify()
        return saved_ref

    def decide_approval(
        self,
        approval_id: ApprovalId,
        run_id: RunId,
        presented_hash: str,
        decision: Decision,
        *,
        expected_version: StateVersion,
        note: str = "",
    ) -> ApprovalRecord:
        """Decide an approval without requiring the working slot (FR-41).

        A research decision (FR-44) is applied to the run straight away; if ARK
        stops in between, the next research step applies it.
        """
        res = self._store.decide_approval(
            approval_id,
            presented_hash,
            decision,
            run_id=run_id,
            expected_version=expected_version,
            note=note,
        )
        if res.kind is ApprovalKind.RESEARCH and self._stages is not None:
            settle_research_decision(self._stages, run_id)
        if res.kind is ApprovalKind.DIRECTION and self._stages is not None:
            settle_direction(self._stages, run_id)
        if res.kind is ApprovalKind.PLAN and self._stages is not None:
            settle_plan(self._stages, run_id)
        self._notify()
        return res

    # -- intake and research (S4.2) --------------------------------------------

    def _require_stages(self) -> StageDeps:
        if self._stages is None:
            raise IntakeError("this dashboard was started without model access")
        return self._stages

    def new_project(self, project_dir: Path, request: NewProject) -> tuple[ProjectId, RunId]:
        """FR-03: a new project from a brief; its run starts in Intake."""
        stages = self._require_stages()
        out = create_project(stages.store, project_dir, request)
        self._notify()
        return out

    def _working(self, run_id: RunId) -> Working | None:
        with self._lock:
            progress = self._progress.get(run_id)
            return progress.view() if progress is not None else None

    def advance_stage(
        self, run_id: RunId, *, wait: bool = False, until_needed: bool = False
    ) -> None:
        """Run the next step in the working slot (FR-20); with `until_needed`, keep going.

        A go that continues stops when the run waits for the user (a gate,
        questions, a pause), at a final state, after a step that failed or
        changed nothing, when the user asks it to stop, or after
        `AUTO_MAX_STEPS`. An unexpected error becomes a problem the project
        page shows, with a reference and a report to copy.
        """
        stages = self._require_stages()
        record = self._store.load_run(run_id)
        started = _now()
        progress = _Progress(
            doing="the next step", started=started, step_started=started, until_needed=until_needed
        )

        def _go_on() -> bool:
            rec = self._store.load_run(run_id)
            approvals = self._store.list_approvals(run_id)
            view = stage_view(rec, self._store.load_events(run_id), approvals)
            if progress.steps == 0:
                progress.doing = view.next_label or "the next step"
                return True
            if not until_needed or progress.stop or progress.steps >= AUTO_MAX_STEPS:
                return False
            if view.next_label is None or any(a.decision is None for a in approvals):
                return False
            progress.doing = view.next_label
            return True

        def _job() -> None:
            try:
                while _go_on():
                    before = self._store.load_run(run_id).version
                    seen = len(self._store.load_events(run_id))
                    with self._lock:
                        progress.step_started = _now()
                    self._notify()
                    next_step(stages, run_id, self._build)
                    progress.steps += 1
                    new = self._store.load_events(run_id)[seen:]
                    if self._store.load_run(run_id).version == before and not new:
                        break  # nothing changed: going on would repeat it
                    if any(e.kind in _SETBACKS for e in new):
                        break
            except Exception as exc:
                record_problem(self._store, run_id, exc, progress.doing)
            finally:
                with self._lock:
                    self._progress.pop(run_id, None)
                self._on_worker_exit()

        with self._lock:
            slot = self._slot_locked()
            if slot is not None:
                raise SlotBusy(slot.project_id, slot.run_id)
            self._active_project = record.project_id
            self._active_run = run_id
            self._progress[run_id] = progress
            if wait:
                self._active_sync = True
            else:
                thread = threading.Thread(target=_job, daemon=True, name=f"ark-stage-{run_id}")
                self._active_thread = thread
                thread.start()
        self._notify()
        if wait:
            _job()

    def stop_after_step(self, run_id: RunId) -> bool:
        """Stop a go after the step that is running; False when nothing runs for this run."""
        with self._lock:
            progress = self._progress.get(run_id)
            if progress is None:
                return False
            progress.stop = True
        self._notify()
        return True

    def unblock_task(self, run_id: RunId, task_id: TaskId, guidance: str = "") -> None:
        """FR-14: give a blocked task 3 more attempts, with the user's guidance; the run resumes."""
        stages = self._require_stages()
        if self._build is None:
            raise IntakeError("this ARK was started without sandbox access for building")
        wiring = wiring_for(self._build, stages, run_id)
        unblock_task(wiring.build_deps(stages, run_id), run_id, task_id, guidance=guidance)
        self._notify()

    def resolve_dispute(
        self, run_id: RunId, task_id: TaskId, test: str, decision: DisputeDecision, note: str
    ) -> None:
        """FR-12: keep or drop a test the worker disputed; the run resumes."""
        if decision is DisputeDecision.CORRECT:
            raise ValueError("correcting a test is done from the command line")
        resolve_dispute(self._store, run_id, task_id, test=test, decision=decision, note=note)
        self._notify()

    def retry_package(self, run_id: RunId) -> str:
        """Resolve a package request again after the resolver gave up, in the background."""
        stages = self._require_stages()
        if self._build is None:
            raise IntakeError("this ARK was started without sandbox access for building")
        wiring = wiring_for(self._build, stages, run_id)
        module = retry_package_request(wiring.build_deps(stages, run_id), run_id)
        self.advance_stage(run_id)
        return module

    def retry_tests(self, run_id: RunId, task_id: TaskId, guidance: str = "") -> None:
        """FR-14: a task's tests were refused twice; write them once more and resume."""
        stages = self._require_stages()
        if self._build is None:
            raise IntakeError("this ARK was started without sandbox access for building")
        wiring = wiring_for(self._build, stages, run_id)
        retry_tests(wiring.build_deps(stages, run_id), run_id, task_id, guidance=guidance)
        self._notify()

    def skip_task(self, run_id: RunId, task_id: TaskId) -> list[TaskId]:
        """FR-14: skip a blocked task; the tasks that depend on it are blocked too."""
        stages = self._require_stages()
        if self._build is None:
            raise IntakeError("this ARK was started without sandbox access for building")
        wiring = wiring_for(self._build, stages, run_id)
        blocked = skip_task(wiring.build_deps(stages, run_id), run_id, task_id)
        self._notify()
        return blocked

    def answer_questions(
        self, run_id: RunId, answers: Mapping[str, str], *, expected_version: StateVersion
    ) -> None:
        """FR-05: answers (blank is a skip) move the run to Research; no slot needed."""
        stages = self._require_stages()
        answer_questions(stages.store, run_id, answers, expected_version=expected_version)
        self._notify()

    def skip_research(self, run_id: RunId, *, expected_version: StateVersion) -> None:
        stages = self._require_stages()
        skip_research(stages, run_id, expected_version=expected_version)
        self._notify()

    def resume_stage(self, run_id: RunId, *, expected_version: StateVersion) -> None:
        """Leave a pause once its cause is fixed; the next step is the user's to start."""
        resume_paused(self._store, run_id, expected_version=expected_version)
        self._notify()

    def relocate_project(self, project_id: ProjectId, new_path: Path) -> ProjectSummary:
        """Point a missing/moved project at a valid existing directory (§6.1)."""
        self._get_project(project_id)
        if not str(new_path).strip() or not new_path.is_absolute():
            raise ValueError(f"new project path must be an absolute path: {new_path}")
        if not new_path.is_dir():
            raise ValueError(f"directory does not exist: {new_path}")
        if self.is_running(project_id):
            raise StaleState("cannot relocate a project while it is actively running")
        summary = self._store.update_project_path(project_id, str(new_path))
        self._notify()
        return summary

    def preview_forget_project(self, project_id: ProjectId) -> ForgetPreview:
        """List counts of ARK records that will be deleted before acting (FR-33)."""
        self._get_project(project_id)
        return self._store.forget_project_preview(project_id)

    def forget_project(self, project_id: ProjectId) -> ForgetPreview:
        """Delete ARK's records for `project_id` only; never touches disk (FR-33, SEC-22)."""
        self._get_project(project_id)
        with self._lock:
            slot = self._slot_locked()
            if slot is not None and slot.project_id == project_id:
                raise SlotBusy(slot.project_id, slot.run_id)
            self._queue = deque(w for w in self._queue if w.project_id != project_id)
        preview = self._store.forget_project(project_id)
        self._notify()
        return preview

    def shutdown(self, timeout_s: float = 5.0) -> None:
        """Wait for the active worker thread and stop auto-dispatching queued work."""
        with self._lock:
            self._shutting_down = True
            self._queue.clear()
            thread = self._active_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)
        self._notify()
