"""B9c: data pipelines and defensive security tools, as project kinds of every pack."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ark.agent.acceptance import tests_prompt as make_tests_prompt
from ark.agent.direction import (
    DATA_DESIGN_RULES,
    DATA_SPEC_NOTE,
    SECURITY_DESIGN_RULES,
    SECURITY_SPEC_NOTE,
    design_prompt,
    spec_prompt,
)
from ark.agent.plan import DATA_PLAN_RULES, SECURITY_PLAN_RULES, plan_prompt
from ark.agent.research import scope_prompt
from ark.app import acceptance_tests as at
from ark.app.acceptance_tests import temp_dir_problems
from ark.app.intake import scope_from_packs
from ark.domain.intake import SupportedScope, judge_scope
from ark.domain.plan import Mark, PlanTask
from ark.domain.redaction import find_secrets
from ark.domain.spec import DATA_SAFETY, TOOL_SAFETY, check_spec, safety_problems
from ark.verify import load_pack

ROOT = Path(__file__).resolve().parents[1]
PACKS = ("python", "typescript", "go", "rust")
SCOPE = SupportedScope({"data_pipeline": "data pipeline"}, ("python",))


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


@pytest.mark.parametrize("pack", PACKS)
def test_every_pack_builds_both_kinds(pack: str) -> None:
    kinds = dict(load_pack(ROOT / "packs" / pack).project_kinds)
    assert kinds["data_pipeline"] == "data pipeline"
    assert kinds["security_tool"] == "security tool (defensive)"


def test_the_scope_check_names_both_kinds_and_declines_attack_tools() -> None:
    prompt = scope_prompt("a brief")
    assert '"data_pipeline"' in prompt and '"security_tool"' in prompt
    assert "attacks systems it is not run on" in prompt and "is `other`" in prompt
    assert "a security library other code imports is `library`" in prompt
    scope = scope_from_packs(ROOT / "packs")
    reply = '{"kind": "%s", "language": "go", "reason": "r"}'
    ok = judge_scope(reply % "security_tool", scope)
    assert ok is not None and ok.supported
    declined = judge_scope(reply % "other", scope)
    assert declined is not None and not declined.supported


def test_a_pipeline_spec_needs_its_safety_criteria() -> None:
    bare = spec_of(["it reads a CSV of orders"])
    assert len(safety_problems(bare, "data_pipeline")) == len(DATA_SAFETY)
    assert all("every data pipeline" in p for p in safety_problems(bare, "data_pipeline"))
    full = spec_of(
        [
            "an invalid row is reported with its line number",
            "running it twice on the same input gives the same output",
            "an empty input file gives an empty output file",
        ]
    )
    assert safety_problems(full, "data_pipeline") == []


def test_a_security_tool_spec_needs_its_safety_criteria() -> None:
    bare = spec_of(["it finds AWS keys in text files"])
    assert len(safety_problems(bare, "security_tool")) == len(TOOL_SAFETY)
    full = spec_of(
        [
            "a malformed or binary file is reported, never a crash",
            "the exit code is 1 when a key is found and 0 otherwise",
        ]
    )
    assert safety_problems(full, "security_tool") == []
    assert safety_problems(bare, "cli") == []


def spec_text(kind: str) -> str:
    return spec_prompt(
        title="t",
        brief="b",
        answers="",
        research="",
        scope=SCOPE,
        kind=kind,
        language="python",
        skills_section="",
    )


def design(kind: str) -> str:
    return design_prompt(
        title="t",
        spec="spec",
        research="",
        scope=SCOPE,
        language="python",
        pack_guidance="",
        skills_section="",
        kind=kind,
    )


def plan(kind: str) -> str:
    return plan_prompt(
        title="t", spec="s", architecture="a", pack_guidance="", skills_section="", kind=kind
    )


def prompt_for_tests(kind: str, language: str = "python") -> str:
    return make_tests_prompt(
        title="t",
        task_title="t",
        goal="g",
        instructions="i",
        criteria=[("C1", "x")],
        manual=(),
        provided=(),
        stubs={},
        used=(),
        test_file="tests/acceptance/test_t1.py",
        existing={},
        skills_section="",
        language=language,
        kind=kind,
    )


def test_each_kinds_rules_reach_its_sessions_only() -> None:
    for kind, spec_note, design_rules, plan_rules in (
        ("data_pipeline", DATA_SPEC_NOTE, DATA_DESIGN_RULES, DATA_PLAN_RULES),
        ("security_tool", SECURITY_SPEC_NOTE, SECURITY_DESIGN_RULES, SECURITY_PLAN_RULES),
    ):
        assert spec_note in spec_text(kind) and spec_note not in spec_text("cli")
        assert design_rules in design(kind) and design_rules not in design("cli")
        assert plan_rules in plan(kind) and plan_rules not in plan("cli")
    assert "temporary folder" in prompt_for_tests("data_pipeline")
    assert "temporary folder" not in prompt_for_tests("cli")
    assert '"AKIA" + "Q" * 16' in prompt_for_tests("security_tool")


@pytest.mark.parametrize(
    ("language", "how"),
    [
        ("python", "`tmp_path`"),
        ("typescript", "mkdtempSync"),
        ("go", "`t.TempDir()`"),
        ("rust", "`std::env::temp_dir()`"),
    ],
)
def test_the_test_rules_name_each_languages_temporary_folder(language: str, how: str) -> None:
    assert how in prompt_for_tests("data_pipeline", language)


@pytest.mark.parametrize(
    ("language", "uses", "lacks"),
    [
        ("python", "def test_c1(tmp_path: Path) -> None:", "def test_c1() -> None:"),
        ("typescript", 'const dir = mkdtempSync(join(tmpdir(), "t-"));', "const dir = '.';"),
        ("go", "dir := t.TempDir()", 'dir := "."'),
        ("rust", 'let dir = std::env::temp_dir().join("t1");', 'let dir = "data";'),
    ],
)
def test_a_pipeline_test_must_use_a_temporary_folder(language: str, uses: str, lacks: str) -> None:
    assert temp_dir_problems(uses, language) == []
    problems = temp_dir_problems(lacks, language)
    assert len(problems) == 1 and "temporary folder" in problems[0]


def task() -> PlanTask:
    return PlanTask(
        tid="T1",
        title="Orders",
        goal="Read orders.",
        criteria=("C1",),
        depends_on=(),
        write_set=("src/orders/core.py",),
        provides=(),
        stubs={},
        uses=(),
        mark=Mark.ROUTINE,
        mark_reason="small",
        refactor=False,
        instructions="Write it.",
    )


def view(kind: str) -> Any:
    return at._TaskView(  # pyright: ignore[reportPrivateUsage]
        task(), ("C1",), (), frozenset(), frozenset(), frozenset({"orders"}), False, kind=kind
    )


NO_TEMP = "def test_c1_reads() -> None:\n    assert True\n"


def test_only_a_pipelines_tests_are_held_to_the_temporary_folder() -> None:
    def temp_refused(kind: str) -> bool:
        return any("temporary folder" in p for p in at.static_problems(NO_TEMP, view(kind)))

    assert temp_refused("data_pipeline")
    assert not temp_refused("security_tool") and not temp_refused("cli")


def test_a_scanners_patterns_and_built_values_pass_arks_secret_check() -> None:
    # A secret scanner's source holds detection patterns, and its tests build
    # secret-looking values from parts: neither may look like a real secret.
    assert find_secrets('AWS = re.compile(r"AKIA[0-9A-Z]{16}")') == ()
    assert find_secrets('key = "AKIA" + "Q" * 16') == ()
    whole = "AKIA" + "Q" * 16  # the literal itself would trip ARK's pre-commit scan
    assert find_secrets(f'key = "{whole}"') != ()
