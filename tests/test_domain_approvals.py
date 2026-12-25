"""Approvals cover exactly the content shown (FR-09) and refuse stale decisions."""

from __future__ import annotations

import pytest

from ark.domain.approvals import (
    ApprovalKind,
    ApprovalRequest,
    Decision,
    content_hash,
    decide,
    still_covers,
)
from ark.domain.errors import StaleApproval

DOCS = {"SPEC.md": "# Spec\nDo the thing.\n", "ARCHITECTURE.md": "# Design\nOne process.\n"}


def h(docs: dict[str, str], kind: ApprovalKind = ApprovalKind.DIRECTION) -> str:
    return content_hash(kind, docs)


def test_hash_is_stable_and_labelled() -> None:
    first = h(DOCS)
    assert first == h(dict(DOCS))
    assert first.startswith("sha256:") and len(first) == len("sha256:") + 64


def test_order_of_documents_does_not_matter() -> None:
    assert h(DOCS) == h(dict(reversed(list(DOCS.items()))))


@pytest.mark.parametrize(
    "changed",
    [
        {**DOCS, "SPEC.md": "# Spec\nDo the thing!\n"},
        {**DOCS, "SPEC.md": "# Spec\nDo the thing.\n\n"},
        {**DOCS, "SPEC.md": "# Spec\nDo the thing. \n"},
        {"SPEC.md": DOCS["SPEC.md"]},
        {**DOCS, "PLAN.md": "extra"},
        {"spec.md": DOCS["SPEC.md"], "ARCHITECTURE.md": DOCS["ARCHITECTURE.md"]},
    ],
)
def test_any_change_changes_the_hash(changed: dict[str, str]) -> None:
    assert h(changed) != h(DOCS)


def test_kind_is_part_of_the_hash() -> None:
    assert h(DOCS, ApprovalKind.DIRECTION) != h(DOCS, ApprovalKind.PLAN)


def test_name_and_body_boundary_is_unambiguous() -> None:
    assert h({"a": "bc"}) != h({"ab": "c"})
    assert h({"a": "b", "c": "d"}) != h({"a": "bcd"})


def test_crlf_counts_as_lf_but_other_bytes_count() -> None:
    assert h({"x": "one\r\ntwo\r\n"}) == h({"x": "one\ntwo\n"})
    assert h({"x": "one\rtwo"}) != h({"x": "one\ntwo"})
    assert h({"x": "one\rtwo"}) != h({"x": "onetwo"})  # a lone CR is a real character


def test_empty_input_is_refused() -> None:
    with pytest.raises(ValueError):
        content_hash(ApprovalKind.PLAN, {})
    with pytest.raises(ValueError):
        content_hash(ApprovalKind.PLAN, {"": "text"})


def test_decision_needs_the_hash_that_was_shown() -> None:
    request = ApprovalRequest(ApprovalKind.DIRECTION, content_hash(ApprovalKind.DIRECTION, DOCS))
    approval = decide(request, request.content_hash, Decision.APPROVE)
    assert approval.decision is Decision.APPROVE
    stale = content_hash(ApprovalKind.DIRECTION, {**DOCS, "SPEC.md": "older"})
    with pytest.raises(StaleApproval):
        decide(request, stale, Decision.APPROVE)


def test_approval_lapses_when_content_changes() -> None:
    current = content_hash(ApprovalKind.PLAN, DOCS)
    approval = decide(ApprovalRequest(ApprovalKind.PLAN, current), current, Decision.APPROVE)
    assert still_covers(approval, current)
    changed = content_hash(ApprovalKind.PLAN, {**DOCS, "PLAN.md": "new task"})
    assert not still_covers(approval, changed)


def test_only_approve_covers_anything() -> None:
    current = content_hash(ApprovalKind.PLAN, DOCS)
    request = ApprovalRequest(ApprovalKind.PLAN, current)
    for decision in (Decision.REQUEST_CHANGES, Decision.STOP):
        assert not still_covers(decide(request, current, decision), current)


def test_document_changes_lists_each_document_and_diffs_only_changed_ones() -> None:
    from ark.domain.approvals import MAX_DIFF_LINES, document_changes

    before = {"A.md": "one\ntwo\n", "B.md": "same\r\n", "Old.md": "x"}
    after = {"A.md": "one\nthree\n", "B.md": "same\n", "New.md": "y"}
    text = document_changes(before, after)
    assert "- `A.md`: changed" in text and "-two\n+three" in text
    assert "- `B.md`: unchanged" in text  # CRLF counts as LF, as in the hash
    assert "- `New.md`: new" in text and "- `Old.md`: removed" in text
    long = document_changes({"L": ""}, {"L": "\n".join(str(i) for i in range(1000))})
    assert "more diff lines; the full text is below" in long
    assert long.count("\n+") <= MAX_DIFF_LINES
