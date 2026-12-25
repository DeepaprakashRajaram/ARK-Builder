"""B7: the security review panel, the dependency audit, and server safety criteria."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.research_fixtures import Step
from tests.test_app_build import CORE, World, build_all, make_world, untar, write

from ark.app import security_review as sr
from ark.app.audit import Audit, audit_lock, locked_versions
from ark.app.direction import approved_direction
from ark.app.final_acceptance import AcceptanceStatus, run_acceptance
from ark.app.security_review import (
    REVIEWED,
    ReviewOutcome,
    review_due,
    review_findings,
    run_problems,
    run_security_review,
)
from ark.domain.ids import RunId
from ark.domain.spec import WEB_SAFETY, check_spec, safety_problems
from ark.verify.npm_tools import integrity_of

# ------------------------------------------------------------------ the review panel

SEC = """\
import pytest

from books.core import add


def test_sec_1_rejects_an_unbounded_title(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        add("x" * 100_000, "Herbert")
"""
FINDING = {
    "test": "test_sec_1_rejects_an_unbounded_title",
    "title": "Unbounded input",
    "severity": "medium",
    "why": "a huge title fills the disk",
}
GUARD = '    if len(title) > 1000:\n        raise ValueError("title too long")\n'
FIXED = CORE.replace(
    "def add(title: str, author: str) -> None:\n",
    "def add(title: str, author: str) -> None:\n" + GUARD,
)


def with_review(world: World) -> World:
    stages = world.build.stages

    def review(rid: RunId, files: Any) -> ReviewOutcome:
        direction = approved_direction(stages, stages.store.load_events(rid))
        assert direction is not None
        return run_security_review(
            stages, rid, files, direction=direction, fail_first=world.build.fail_first
        )

    world.build = replace(world.build, security_review=review)
    return world


def findings_step(*submissions: dict[str, Any]) -> Step:
    return Step(submit=list(submissions), tool="submit_findings")


@pytest.fixture
def built(tmp_path: Path) -> World:
    world = with_review(make_world(tmp_path))
    build_all(world)
    return world


def test_a_finding_with_a_failing_test_must_be_fixed_before_handover(built: World) -> None:
    built.sessions.queue.append(findings_step({"content": SEC, "findings": [FINDING]}))
    out = run_acceptance(built.build, built.run_id)
    assert out.status is AcceptanceStatus.REPAIR  # the finding's test fails on the built code
    events = built.flow.store.load_events(built.run_id)
    recorded = next(
        e for e in events if e.kind == "tests.recorded" and e.payload["plan_task"] == "security-1"
    )
    assert recorded.payload["path"] == "tests/acceptance/test_security_1.py"
    assert [f["title"] for f in review_findings(events)] == ["Unbounded input"]
    assert not review_due(events)
    repair = built.verifier.calls[-1]
    assert any("test_sec_1" in t for t in repair.expected_tests or ())
    # Integration repair fixes it; final acceptance then passes, and no second review runs.
    built.sessions.queue.append(write("src/books/core.py", FIXED))
    built.until()
    assert run_acceptance(built.build, built.run_id).status is AcceptanceStatus.HANDOVER
    assert sum(1 for e in built.flow.store.load_events(built.run_id) if e.kind == REVIEWED) == 1


def test_a_finding_whose_test_passes_is_refused(built: World) -> None:
    passing = SEC.replace(
        'with pytest.raises(ValueError):\n        add("x" * 100_000, "Herbert")',
        "add('Dune', 'Herbert')",
    )
    built.sessions.queue.append(
        findings_step({"content": passing, "findings": [FINDING]}, {"content": "", "findings": []})
    )
    out = run_acceptance(built.build, built.run_id)
    assert out.status is AcceptanceStatus.HANDOVER  # nothing confirmed: nothing to repair
    events = built.flow.store.load_events(built.run_id)
    assert not any(
        e.kind == "tests.recorded" and e.payload["plan_task"] == "security-1" for e in events
    )
    assert review_findings(events) == []


def test_no_review_runs_while_milestones_remain_or_without_a_reviewer(tmp_path: Path) -> None:
    world = make_world(tmp_path)  # no security_review wired
    build_all(world)
    assert run_acceptance(world.build, world.run_id).status is AcceptanceStatus.HANDOVER
    assert review_due(world.flow.store.load_events(world.run_id))


def test_a_finding_test_must_fail_for_its_assertion() -> None:
    path = "tests/acceptance/test_security_1.py"
    key = "tests.acceptance.test_security_1::test_sec_1_x"
    assert (
        run_problems(
            {key: (False, "failure: AssertionError: assert 1 == 2")}, path, ["test_sec_1_x"]
        )
        == []
    )
    assert (
        run_problems(
            {key: (False, "failure: Failed: DID NOT RAISE <class 'ValueError'>")},
            path,
            ["test_sec_1_x"],
        )
        == []
    )
    passes = run_problems({key: (True, "")}, path, ["test_sec_1_x"])
    assert "passes on the current code" in passes[0]
    broken = run_problems({key: (False, "error: ImportError: no name 'x'")}, path, ["test_sec_1_x"])
    assert "another reason" in broken[0]
    assert "did not run" in run_problems({}, path, ["test_sec_1_x"])[0]


@pytest.mark.parametrize(
    ("content", "findings", "fragment"),
    [
        ("def test_x():\n    assert False\n", [], "test_sec_"),
        (SEC, [], "not a finding's test"),
        (SEC, [FINDING, {**FINDING, "test": "test_sec_2_y"}], "not in the file"),
        (SEC.replace("with pytest", "pytest.skip('x')\n    with pytest"), [FINDING], "skip"),
        ("def test_sec_1(:\n", [FINDING], "not valid Python"),
    ],
)
def test_the_finding_file_is_checked_before_it_runs(
    content: str, findings: list[dict[str, str]], fragment: str
) -> None:
    parsed = [sr.Finding(**f) for f in findings]
    problems = sr.static_problems(content, parsed, "python", "tests/acceptance/test_security_1.py")
    assert any(fragment in p for p in problems), problems


# ------------------------------------------------------------------ the audit


class Osv:
    def __init__(self, known: dict[tuple[str, str], tuple[str, ...]], error: str = "") -> None:
        self.known_ids = known
        self.error = error
        self.asked: list[tuple[str, str, str]] = []

    def known(self, ecosystem: str, name: str, version: str) -> tuple[tuple[str, ...], str]:
        self.asked.append((ecosystem, name, version))
        if self.error:
            return (), self.error
        return self.known_ids.get((name, version), ()), ""


LOCKS = {
    "requirements.lock": b"# ARK\ntabulate==0.9.0 --hash=sha256:" + b"a" * 64 + b"\n",
    "package-lock.json": (
        '{"lockfileVersion": 3, "packages": {"": {}, "node_modules/ms": {"version": "2.1.3", '
        '"resolved": "https://registry.npmjs.org/ms/-/ms-2.1.3.tgz", "integrity": "'
        + integrity_of(b"ms")
        + '"}}}'
    ).encode(),
}


def test_every_locked_version_is_audited_and_an_advisory_makes_the_run_incomplete() -> None:
    assert locked_versions(LOCKS) == [("PyPI", "tabulate", "0.9.0"), ("npm", "ms", "2.1.3")]
    osv = Osv({("ms", "2.1.3"): ("GHSA-xxxx",)})
    audit = audit_lock(LOCKS, osv)
    assert osv.asked == [("PyPI", "tabulate", "0.9.0"), ("npm", "ms", "2.1.3")]
    assert audit.checked == 2 and "ms 2.1.3 (GHSA-xxxx)" in audit.reason()
    assert Audit.from_json(audit.to_json()) == audit
    assert any("GHSA-xxxx" in line for line in audit.lines())


def test_an_audit_osv_cannot_answer_is_shown_but_does_not_fail_the_run() -> None:
    audit = audit_lock(LOCKS, Osv({}, error="OSV unreachable"))
    assert audit.reason() == "" and audit.checked == 0
    assert any("Not checked" in line for line in audit.lines())
    assert audit_lock(LOCKS, None).lines() == ["- Not audited: this ARK has no advisory source."]
    assert audit_lock({}, Osv({})).lines() == ["- The project locks no third-party packages."]


def test_the_handover_records_the_audit(built: World) -> None:
    from tests.test_app_handover import INFO

    from ark.app.handover import run_handover

    built.build = replace(built.build, security_review=None)
    assert run_acceptance(built.build, built.run_id).status is AcceptanceStatus.HANDOVER
    run_handover(built.build, built.run_id, INFO)
    events = built.flow.store.load_events(built.run_id)
    assert any(e.kind == "handover.audited" for e in events)
    repo = built.build.repair.repo
    evidence = untar(repo.archive(repo.tip()))["EVIDENCE.md"].decode()
    assert "## Dependency audit" in evidence and "## Security review" in evidence


# ------------------------------------------------------------------ server safety criteria


def spec_of(texts: list[str]) -> Any:
    raw = {
        "goals": ["g"],
        "criteria": [
            {"id": f"C{i}", "text": t, "check": "test", "source": "brief"}
            for i, t in enumerate(texts, start=1)
        ],
        "assumptions": [],
        "out_of_scope": [],
    }
    checked = check_spec(raw, stored=True)
    assert checked.spec is not None
    return checked.spec


def test_a_server_spec_needs_its_safety_criteria() -> None:
    bare = spec_of(["`GET /` answers 200"])
    assert len(safety_problems(bare, "http_api")) == len(WEB_SAFETY)
    assert safety_problems(bare, "cli") == []
    full = spec_of(
        [
            "every response sends `X-Content-Type-Options: nosniff`",
            "a body over 1 MB answers 413",
            "bad JSON answers 400",
            "no error response shows a traceback",
        ]
    )
    assert safety_problems(full, "web_app") == []


def test_the_python_template_lints_the_shipped_code_for_security() -> None:
    import tomllib

    root = Path(__file__).resolve().parents[1]
    config = tomllib.loads((root / "packs/python/template/pyproject.toml").read_text("utf-8"))
    lint = config["tool"]["ruff"]["lint"]
    for rule in ("S102", "S307", "S602", "S608", "S301", "S506", "S324", "S501", "S104"):
        assert rule in lint["select"], rule
    assert lint["per-file-ignores"] == {"tests/**": ["S"]}


def test_a_known_advisory_in_the_lock_makes_the_handover_incomplete(built: World) -> None:
    from tests.test_app_handover import INFO

    from ark.app.handover import Label, run_handover
    from ark.domain.ids import AttemptId
    from ark.domain.values import ValidatedTree

    built.build = replace(built.build, security_review=None)
    assert run_acceptance(built.build, built.run_id).status is AcceptanceStatus.HANDOVER
    repo = built.build.repair.repo
    tip = repo.tip()
    files = {**untar(repo.archive(tip)), "requirements.lock": LOCKS["requirements.lock"]}
    repo.accept(repo.stage_candidate(ValidatedTree(files), AttemptId("lock")), tip)
    osv = Osv({("tabulate", "0.9.0"): ("PYSEC-1",)})
    built.build = replace(built.build, stages=replace(built.build.stages, advisories=osv))
    out = run_handover(built.build, built.run_id, INFO)
    assert out.label is Label.INCOMPLETE
    evidence = untar(repo.archive(repo.tip()))["EVIDENCE.md"].decode()
    assert "tabulate 0.9.0 (PYSEC-1)" in evidence


def test_every_pack_file_has_lf_line_endings() -> None:
    # B7: a template edited with CRLF broke the scaffold's pyproject edits (the
    # repository's rule is eol=lf); ARK reads pack files from the working tree.
    root = Path(__file__).resolve().parents[1] / "packs"
    crlf = sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and b"\r\n" in p.read_bytes()
    )
    assert crlf == []
