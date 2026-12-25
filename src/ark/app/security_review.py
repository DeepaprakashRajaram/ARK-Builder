"""The security review panel (B7): a finding counts only with a test that fails now.

Once per build, after the last milestone is built and before final acceptance,
a review session reads the spec, the design and the source and sends findings,
each with a test (`test_sec_<n>_...`). ARK runs the file on the current code:

- a test that passes is no finding (the property already holds);
- a test that fails for another reason than an assertion (an import, a name,
  a syntax error) is refused, so a broken test cannot pass as a finding;
- a file whose every test fails because its assertion does not hold is
  recorded like an acceptance test (`tests.recorded`, plan task
  `security-<n>`). Final acceptance then runs it, and integration repair must
  make it pass without changing it.

No findings, and a session that cannot finish, are recorded too, so the
evidence says what the review found.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ark.agent.direction import Submissions, build_checked_submit
from ark.agent.roles import SessionKind
from ark.agent.security import FINDINGS_SCHEMA, SUBMIT_FINDINGS, security_prompt
from ark.app.acceptance_tests import (
    FailFirst,
    acceptance_secret_problems,
    go_test_names,
    good_failure,
    rust_test_names,
    tofu_test_names,
    ts_test_names,
)
from ark.app.direction import ApprovedDirection, lead_session, why_none
from ark.app.intake import StageDeps
from ark.app.reopen import since_reopen
from ark.app.research import prepare_stage_skills, record_loads
from ark.domain.ids import RunId, TaskId
from ark.domain.intake import as_list, as_object
from ark.domain.values import Event, Stage, StateChange
from ark.verify.go_integrity import check_go_integrity_lint
from ark.verify.integrity import check_integrity_lint
from ark.verify.rust_integrity import check_rust_integrity_lint
from ark.verify.terraform_integrity import check_tofu_integrity_lint
from ark.verify.ts_integrity import check_ts_integrity_lint

REVIEWED = "security.reviewed"
PREFIX = "security-"
TEST_PREFIX = "test_sec_"
#: B9a: Go's test names must start with `Test` and a capital.
GO_TEST_PREFIX = "TestSec"


def prefix_for(language: str) -> str:
    return GO_TEST_PREFIX if language == "go" else TEST_PREFIX


POINT = 1_000_000
#: The review's limit, in micropoints (30 points), and its turns.
LIMIT = 30 * POINT
TURNS = 24
#: What a failing assertion looks like in pytest and node:test (not an import or name error).
ASSERTION = (
    "AssertionError",
    "DID NOT RAISE",
    "assert ",
    "Expected values",
    "should equal",
    "should loosely",
    "The expression evaluated to a falsy value",
    "Missing expected exception",
    "Missing expected rejection",
    "Got unwanted exception",
    "Got unwanted rejection",
)


@dataclass(frozen=True)
class Finding:
    test: str
    title: str
    severity: str
    why: str


@dataclass(frozen=True)
class ReviewOutcome:
    done: bool  # the review is recorded (with or without findings)
    detail: str
    infra_error: str = ""


def review_due(events: Sequence[Event]) -> bool:
    """This build has not been reviewed yet (a reopened project is reviewed again)."""
    return not any(e.kind == REVIEWED for e in since_reopen(events))


def security_tasks(events: Sequence[Event]) -> list[str]:
    """Every review's recorded plan task, in order: their tests stay for good."""
    return list(
        dict.fromkeys(
            str(e.payload.get("plan_task"))
            for e in events
            if e.kind == "tests.recorded" and str(e.payload.get("plan_task", "")).startswith(PREFIX)
        )
    )


def test_file(number: int, language: str) -> str:
    if language == "typescript":
        return f"tests/acceptance/security_{number}.test.ts"
    if language == "go":
        return f"tests/acceptance/security_{number}_test.go"
    if language == "rust":
        return f"tests/security_{number}.rs"
    if language == "terraform":
        return f"tests/security_{number}.tftest.hcl"
    return f"tests/acceptance/test_security_{number}.py"


def findings_of(raw: Mapping[str, object]) -> list[Finding] | None:
    items = as_list(raw.get("findings"))
    if items is None:
        return None
    out: list[Finding] = []
    for item in items:
        entry = as_object(item) or {}
        fields = [entry.get(k) for k in ("test", "title", "severity", "why")]
        if not all(isinstance(v, str) and v.strip() for v in fields):
            return None
        out.append(Finding(*(str(v).strip() for v in fields)))
    return out


def test_names(content: str, language: str) -> list[str] | None:
    """The test names in the file, or None if it does not parse."""
    if language == "typescript":
        return ts_test_names(content)
    if language == "go":
        return go_test_names(content)
    if language == "rust":
        return rust_test_names(content)
    if language == "terraform":
        return tofu_test_names(content)
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return None
    return [
        n.name
        for n in tree.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name.startswith("test")
    ]


def static_problems(
    content: str, findings: Sequence[Finding], language: str, path: str
) -> list[str]:
    names = test_names(content, language)
    if names is None:
        return ["the file is not valid Python"]
    prefix = prefix_for(language)
    problems = [
        f"{n}: name each test {prefix}<n>_<what>" for n in names if not n.startswith(prefix)
    ]
    claimed = {f.test for f in findings}
    problems += [f"{n} is not a finding's test" for n in names if n not in claimed]
    problems += [
        f"{t} is named by a finding but not in the file" for t in sorted(claimed - set(names))
    ]
    if len(set(names)) != len(names):
        problems.append("two tests have the same name")
    lint = {
        "typescript": check_ts_integrity_lint,
        "go": check_go_integrity_lint,
        "rust": check_rust_integrity_lint,
        "terraform": check_tofu_integrity_lint,
    }.get(language, check_integrity_lint)
    problems += [f.format_short() for f in lint({path: content.encode("utf-8")})]
    return problems + acceptance_secret_problems(content)


def run_problems(
    results: Mapping[str, tuple[bool, str]], path: str, names: Sequence[str]
) -> list[str]:
    """Each test must fail on the current code, because its assertion does not hold."""
    module = path.removesuffix(".py").replace("/", ".")
    if path.endswith("_test.go"):
        module = path.rsplit("/", 1)[0].replace("/", ".")  # Go's ids name the package (B9a)
    elif path.endswith(".tftest.hcl"):
        module = path.removesuffix(".tftest.hcl").replace("/", ".")  # B9d
    elif path.endswith(".rs"):
        module = path.removesuffix(".rs").replace("/", ".")  # a Rust test target (B9b)
    by_name = {
        key.rsplit("::", 1)[-1]: value
        for key, value in results.items()
        if key.startswith((path, module, path.replace("/", ".")))
    }
    problems: list[str] = []
    for name in names:
        found = by_name.get(name)
        if found is None:
            problems.append(f"{name} did not run")
            continue
        ok, detail = found
        if ok:
            problems.append(f"{name} passes on the current code, so it shows no problem")
        elif not good_failure(detail, ASSERTION):
            problems.append(
                f"{name} fails for another reason than the property (an import, a name, an "
                f"error in the test?): {detail[:300]}"
            )
    return problems


#: Run the review for one build: the run, the project's files at the built tip.
SecurityReview = Callable[[RunId, Mapping[str, bytes]], ReviewOutcome]


def run_security_review(
    deps: StageDeps,
    run_id: RunId,
    files: Mapping[str, bytes],
    *,
    direction: ApprovedDirection,
    fail_first: FailFirst,
) -> ReviewOutcome:
    events = deps.store.load_events(run_id)
    number = 1 + sum(1 for e in events if e.kind == REVIEWED)
    path = test_file(number, direction.language)
    task_id = TaskId(f"{PREFIX}review-{number}")
    record = Submissions()
    accepted: list[tuple[list[Finding], tuple[str, ...]]] = []
    infra: list[str] = []

    def check(raw: Mapping[str, object]) -> Sequence[str]:
        content = raw.get("content")
        findings = findings_of(raw)
        if not isinstance(content, str) or findings is None:
            return ["send `content` (the test file, or empty) and `findings`"]
        if not content.strip():
            if findings:
                return ["findings need their tests in `content`"]
            accepted.append(([], ()))
            return []
        if not findings:
            return ["a test file needs its findings; send empty `content` when there are none"]
        problems = static_problems(content, findings, direction.language, path)
        if problems:
            return problems
        run = fail_first({**files, path: content.encode("utf-8")})
        if run.infra_error:
            infra.append(run.infra_error)
            return [f"ARK could not run the tests ({run.infra_error}). Stop now."]
        names = test_names(content, direction.language) or []
        problems = run_problems(run.results or {}, path, names)
        if problems:
            return problems
        ids = tuple(k for k in (run.results or {}) if k.rsplit("::", 1)[-1] in set(names))
        accepted.append((findings, ids))
        return []

    submit = build_checked_submit(
        SUBMIT_FINDINGS,
        "Send the findings and their test file. ARK runs it on the current code and replies.",
        FINDINGS_SCHEMA,
        check,
        record,
    )
    sources = {
        p: data.decode("utf-8", errors="replace")
        for p, data in files.items()
        if p.startswith("src/")
    }

    def build(skills_section: str) -> str:
        return security_prompt(
            title=direction.title,
            spec=direction.spec_md,
            architecture=direction.architecture_md,
            sources=sources,
            test_file=path,
            language=direction.language,
            skills_section=skills_section,
        )

    prompt, skill_tools, loads, _ = prepare_stage_skills(
        deps, run_id, task_id, direction.language, build, Stage.REVIEW
    )
    outcome = lead_session(
        deps,
        run_id,
        task_id=task_id,
        tools=(submit, *skill_tools),
        prompt=prompt,
        limit=LIMIT,
        turns=TURNS,
        kind=SessionKind.SECURITY_REVIEW,
    )
    record_loads(deps, run_id, task_id, loads)
    if infra and not accepted:
        return ReviewOutcome(False, "the review could not run its tests", infra[-1])
    if record.accepted is None or not accepted:
        reason = why_none(outcome, record, session="the security review", thing="finding file")
        _record(
            deps, run_id, [Event(REVIEWED, {"number": number, "findings": "[]", "error": reason})]
        )
        return ReviewOutcome(True, f"security review: {reason}")
    findings, ids = accepted[-1]
    content = str(record.accepted["content"])
    payload = [
        {"test": f.test, "title": f.title, "severity": f.severity, "why": f.why} for f in findings
    ]
    recorded: list[Event] = []
    if findings:
        recorded.append(
            Event(
                "tests.recorded",
                {
                    "task_id": task_id,
                    "plan_task": f"{PREFIX}{number}",
                    "path": path,
                    "content": content,
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "expected_tests": json.dumps(list(ids)),
                    "criterion_tests": "{}",
                },
            )
        )
    recorded.append(Event(REVIEWED, {"number": number, "findings": json.dumps(payload)}))
    _record(deps, run_id, recorded)
    return ReviewOutcome(
        True, f"security review: {len(findings)} finding(s), each with a failing test"
    )


def review_findings(events: Sequence[Event]) -> list[dict[str, str]]:
    """Every finding this build's review confirmed, for EVIDENCE.md."""
    out: list[dict[str, str]] = []
    for e in since_reopen(events):
        if e.kind == REVIEWED:
            out += [
                {str(k): str(v) for k, v in (as_object(item) or {}).items()}
                for item in as_list(json.loads(str(e.payload.get("findings") or "[]"))) or []
            ]
    return out


def review_error(events: Sequence[Event]) -> str:
    found = next((e for e in reversed(since_reopen(events)) if e.kind == REVIEWED), None)
    return str(found.payload.get("error") or "") if found is not None else "not reviewed"


def _record(deps: StageDeps, run_id: RunId, events: Sequence[Event]) -> None:
    record = deps.store.load_run(run_id)
    deps.store.append(list(events), StateChange(run_id=run_id, expected_version=record.version))


__all__ = [
    "PREFIX",
    "REVIEWED",
    "Finding",
    "ReviewOutcome",
    "SecurityReview",
    "review_due",
    "review_error",
    "review_findings",
    "run_problems",
    "run_security_review",
    "security_tasks",
    "static_problems",
    "test_file",
]
