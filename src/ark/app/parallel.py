"""Parallel workers (B8, ADR-027 §3): write the tests of ready tasks while one task builds.

With 2 workers (the default) or 3, while the next task's build attempt runs,
ARK writes the acceptance tests of up to `workers - 1` other tasks that are
ready (pending, every task they depend on is done). Their tests then wait,
recorded, until each is built in plan order. Builds themselves stay one at a
time: two candidates on one branch would need a merge step.

Every thread writes to the same store through `OwnedStore`. A write that lost
a race (`StaleState`: another thread wrote first) is retried on the new version
only when it is still right: when it records events alone, or when the run's
status is what this thread last read and every task it changes is this
thread's own. Anything else is raised as before.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, cast

from ark.domain.errors import StaleState
from ark.domain.ids import RunId, TaskId
from ark.domain.plan import Plan, ancestors
from ark.domain.ports import Store
from ark.domain.run import RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event, RunRecord, StateChange

MAX_RETRIES = 20
WORKERS = (1, 2, 3)


class OwnedStore:
    """A `Store` shared by worker threads; each thread owns the tasks it works on."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._local = threading.local()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    @contextmanager
    def owning(self, *tasks: TaskId) -> Generator[None]:
        before = self._owned()
        self._local.owned = frozenset(tasks)
        try:
            yield
        finally:
            self._local.owned = before

    def load_run(self, run_id: RunId) -> RunRecord:
        record = self._store.load_run(run_id)
        seen = self._seen()
        seen[run_id] = record.status
        self._local.seen = seen
        return record

    def _owned(self) -> frozenset[TaskId]:
        empty: frozenset[TaskId] = frozenset()
        return cast("frozenset[TaskId]", getattr(self._local, "owned", empty))

    def _seen(self) -> dict[RunId, RunStatus]:
        empty: dict[RunId, RunStatus] = {}
        return cast("dict[RunId, RunStatus]", getattr(self._local, "seen", empty))

    def append(self, events: Sequence[Event], change: StateChange) -> None:
        for _ in range(MAX_RETRIES):
            try:
                self._store.append(events, change)
                return
            except StaleState:
                current = self._store.load_run(change.run_id)
                if not self._may_rebase(change, current):
                    raise
                change = StateChange(
                    run_id=change.run_id,
                    run=change.run,
                    tasks=change.tasks,
                    expected_version=current.version,
                )
        raise StaleState("the store kept changing under a worker")

    def _may_rebase(self, change: StateChange, current: RunRecord) -> bool:
        if change.run is None and not change.tasks:
            return True  # events alone: nothing they say depends on the version
        unchanged = self._seen().get(change.run_id) == current.status
        return unchanged and set(change.tasks) <= self._owned()


def shared(store: Store) -> tuple[Store, OwnedStore]:
    """The store as worker threads use it, and its owner control."""
    owned = store if isinstance(store, OwnedStore) else OwnedStore(store)
    return cast(Store, owned), owned


def ready_ahead(
    plan: Plan, tasks: Mapping[TaskId, TaskStatus], current: str, workers: int
) -> list[str]:
    """Up to `workers - 1` pending tasks, other than `current`, whose dependencies are done."""
    done = {str(t) for t, s in tasks.items() if s.state is TaskState.DONE}
    ready = [
        t.tid
        for t in plan.tasks
        if t.tid != current
        and tasks.get(TaskId(t.tid)) is not None
        and tasks[TaskId(t.tid)].state is TaskState.PENDING
        and ancestors(plan.tasks, t.tid) <= done
    ]
    return ready[: max(0, workers - 1)]


def alongside(
    main: Callable[[], object], ahead: Sequence[Callable[[], object]]
) -> tuple[object, list[BaseException]]:
    """Run `main` here and each of `ahead` in its own thread; wait for all of them.

    Returns `main`'s result and what the threads raised (a lookahead's failure
    never stops the build: the task's tests are written later, in plan order).
    """
    errors: list[BaseException] = []

    def guard(job: Callable[[], object]) -> None:
        try:
            job()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=guard, args=(job,), daemon=True) for job in ahead]
    for t in threads:
        t.start()
    try:
        result = main()
    finally:
        for t in threads:
            t.join()
    return result, errors


__all__ = ["MAX_RETRIES", "WORKERS", "OwnedStore", "alongside", "ready_ahead", "shared"]
