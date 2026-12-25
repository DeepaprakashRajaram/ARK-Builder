"""Package vetting rules and the critique check (S4.3 baseline plan, steps 2 and 5)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from ark.domain.critique import (
    Severity,
    blockers,
    check_critique,
    findings_from_json,
    findings_to_json,
)
from ark.domain.vetting import (
    FlagKind,
    PackageFacts,
    VettingRules,
    months_between,
    python_allowed,
    removed_module_uses,
    vet_packages,
)

RULES = VettingRules((3, 13), 24, {"imghdr": "3.13", "distutils": "3.12", "future_mod": "3.15"})
TODAY = date(2026, 12, 23)


@pytest.mark.parametrize(
    ("spec", "ok"),
    [
        ("", True),
        (">=3.8", True),
        (">=3.8,<4", True),
        ("<3.12", False),
        ("<=3.12", False),
        (">=3.14", False),
        ("!=3.13.*", False),
        ("==3.*", True),
        ("~=3.10", True),
        ("~=3.10.1", False),
        (">=3.7, !=3.0.*, !=3.1.*", True),
        ("> 3.13", False),
    ],
)
def test_requires_python_is_read_against_the_target(spec: str, ok: bool) -> None:
    assert python_allowed(spec, (3, 13)) is ok


def test_unreadable_requires_python_is_not_guessed() -> None:
    assert python_allowed(">=3.8; os_name == 'nt'", (3, 13)) is None


def test_months_count_whole_months() -> None:
    assert months_between(date(2024, 12, 23), TODAY) == 24
    assert months_between(date(2024, 12, 24), TODAY) == 23


def test_only_removals_up_to_the_target_count() -> None:
    assert RULES.removed_for_target() == {"imghdr": "3.13", "distutils": "3.12"}


def test_removed_modules_are_found_as_uses_not_as_mentions() -> None:
    removed = RULES.removed_for_target()
    assert removed_module_uses(removed, packages=[], code=[], prose=["We avoid imghdr."]) == ()
    found = removed_module_uses(
        removed, packages=["distutils"], code=["kind(p) -> str  # via imghdr"], prose=[]
    )
    assert [f.subject for f in found] == ["distutils", "imghdr"]
    assert all(f.kind is FlagKind.REMOVED_MODULE and f.blocks for f in found)
    prose = removed_module_uses(removed, packages=[], code=[], prose=["calls imghdr.what(path)"])
    assert [f.subject for f in prose] == ["imghdr"]


def _facts(**kw: object) -> PackageFacts:
    return replace(PackageFacts("pkg", True, "1.0", date(2026, 1, 1)), **kw)


def test_flags_and_which_ones_a_reason_can_accept() -> None:
    facts = {
        "stale": _facts(name="stale", last_release=date(2022, 1, 1)),
        "yanked": _facts(name="yanked", yanked=True),
        "py": _facts(name="py", requires_python="<3.10"),
        "fine": _facts(name="fine"),
        "gone": PackageFacts("gone", found=False),
        "offline": PackageFacts("offline", found=False, error="PyPI unreachable"),
    }
    accepted = {"stale": "frozen format", "py": "please", "yanked": "pinned older"}
    flags = vet_packages(list(facts), facts, RULES, today=TODAY, accepted=accepted)
    by = {(f.subject, f.kind): f for f in flags}
    assert not by[("stale", FlagKind.STALE)].blocks  # accepted with a reason
    assert not by[("yanked", FlagKind.YANKED)].blocks
    assert by[("py", FlagKind.PYTHON)].blocks  # would not install: cannot be accepted
    assert by[("gone", FlagKind.UNKNOWN)].blocks
    assert not by[("offline", FlagKind.UNVETTED)].blocks  # shown at the gate instead
    assert not any(f.subject == "fine" for f in flags)


def test_a_critique_is_checked_and_round_trips() -> None:
    raw = {
        "findings": [
            {"severity": "blocker", "concerns": "C2", "reason": "pickle on shared files"},
            {"severity": "note", "concerns": "Interfaces", "reason": "name the error type"},
        ]
    }
    got = check_critique(raw, criteria=("C1", "C2"))
    assert got.findings is not None and not got.problems
    assert [f.severity for f in blockers(got.findings)] == [Severity.BLOCKER]
    assert findings_from_json(findings_to_json(got.findings)) == got.findings
    assert check_critique({"findings": []}, criteria=()).findings == ()


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ({}, "must be a list"),
        ({"findings": [{"severity": "major", "concerns": "C1", "reason": "r"}]}, "severity"),
        ({"findings": [{"severity": "note", "concerns": "C9", "reason": "r"}]}, "no criterion C9"),
        ({"findings": [{"severity": "note", "concerns": "C1", "reason": ""}]}, "reason"),
    ],
)
def test_bad_critiques_are_sent_back(raw: dict[str, object], why: str) -> None:
    got = check_critique(raw, criteria=("C1",))
    assert got.findings is None and why in " ".join(got.problems)


def test_the_python_pack_carries_the_vetting_rules() -> None:
    from pathlib import Path

    from ark.app.vetting import vetting_from_packs

    rules = vetting_from_packs(Path(__file__).resolve().parents[1] / "packs")["python"]
    assert rules.target_python == (3, 13) and rules.stale_after_months == 24
    removed = rules.removed_for_target()
    assert {"imghdr", "telnetlib", "cgi", "distutils", "imp"} <= set(removed)
