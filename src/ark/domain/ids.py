"""Typed identifiers. Plain strings at runtime; distinct types for the checker."""

from __future__ import annotations

from typing import NewType

ProjectId = NewType("ProjectId", str)
RunId = NewType("RunId", str)
TaskId = NewType("TaskId", str)
AttemptId = NewType("AttemptId", str)
ApprovalId = NewType("ApprovalId", str)
CommitId = NewType("CommitId", str)
RefName = NewType("RefName", str)

# Version of a run's state as the user last saw it. Commands carry it, so a
# click made against an outdated view is refused (ARCHITECTURE §4.1).
StateVersion = NewType("StateVersion", int)
