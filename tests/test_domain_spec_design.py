"""Spec and design checks, rendering and boundary rules (S4.3; FR-06, FR-45, FR-46)."""

from __future__ import annotations

from typing import Any

import pytest
from tests.direction_fixtures import design_submission, spec_submission
from tests.research_fixtures import LINKS

from ark.domain.design import (
    BoundaryRules,
    ModuleRule,
    check_design,
    render_architecture,
    render_decisions,
)
from ark.domain.spec import (
    CheckMethod,
    Source,
    check_spec,
    render_spec,
    spec_from_json,
    spec_to_json,
    vague_words,
)
from ark.verify.boundaries import check_boundaries, module_name

CRITERIA = ("C1", "C2", "C3")


def _design(**changes: Any) -> Any:
    return check_design(
        design_submission(**changes), criteria=CRITERIA, research_links=LINKS, languages=("python",)
    )


# ------------------------------------------------------------------ spec (FR-06)


def test_a_good_spec_passes_and_round_trips() -> None:
    got = check_spec(spec_submission())
    assert got.ok and got.spec is not None
    assert got.spec.ids() == CRITERIA
    assert got.spec.criteria[2].check is CheckMethod.MANUAL
    assert spec_from_json(spec_to_json(got.spec)) == got.spec


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"criteria": []}, "criteria"),
        ({"goals": []}, "goals"),
        ({"criteria": [{"id": "C2", "text": "x", "check": "test"}]}, "id 'C1'"),
        ({"criteria": [{"id": "C1", "text": "x", "check": "maybe"}]}, "'test' or 'manual'"),
        ({"criteria": [{"id": "C1", "text": "x", "check": "manual"}]}, "manual_reason"),
        ({"criteria": [{"id": "C1", "text": "", "check": "test"}]}, "text"),
        ({"criteria": [{"id": "C1", "text": "x", "check": "test"}]}, "`source` must be"),
        (
            {"criteria": [{"id": "C1", "text": "x", "check": "test", "source": "safety"}]},
            "needs `why`",
        ),
        (
            {"criteria": [{"id": "C1", "text": "Lists fast.", "check": "test", "source": "brief"}]},
            "'fast' is vague",
        ),
    ],
)
def test_bad_specs_are_sent_back(changes: dict[str, Any], why: str) -> None:
    got = check_spec(spec_submission(**changes))
    assert not got.ok and why in " ".join(got.problems)


def test_the_rendered_spec_carries_intake_assumptions_and_research_status() -> None:
    spec = check_spec(spec_submission()).spec
    assert spec is not None
    text = render_spec(
        spec,
        title="Books",
        intake_assumptions=["Top 10 (skipped) top 10"],
        research_note="Research was skipped at the user's request.",
    )
    assert "- **C3** The help text reads well. *(check: manual: taste; from: answer)*" in text
    assert "- Top 10 (skipped) top 10" in text and "- One user." in text
    assert "Research was skipped" in text


def test_a_vague_word_passes_with_a_concrete_value() -> None:
    assert vague_words("Search is fast.") == ("fast",)
    assert vague_words("Search is fast: under 200 ms for 10,000 books.") == ()
    assert vague_words("Errors are handled properly: exit 2 and print `error: …`.") == ()
    assert vague_words('Shows a "quick" hint.') == ()
    assert vague_words("A breakfast list; a robustness-free tool.") == ()  # whole words only


def _criteria(n: int) -> list[dict[str, Any]]:
    return [
        {"id": f"C{i}", "text": f"Rule {i}.", "check": "test", "source": "brief"}
        for i in range(1, n + 1)
    ]


def test_a_large_spec_needs_a_size_reason_shown_in_the_document() -> None:
    assert check_spec(spec_submission(criteria=_criteria(25))).ok
    big = check_spec(spec_submission(criteria=_criteria(26)))
    assert not big.ok and "size_reason" in " ".join(big.problems)
    groups = [
        {"name": "Read", "criteria": [f"C{i}" for i in range(1, 14)]},
        {"name": "Write", "criteria": [f"C{i}" for i in range(14, 27)]},
    ]
    why = check_spec(
        spec_submission(criteria=_criteria(26), size_reason="Two file formats.", milestones=groups)
    )
    assert why.ok and why.spec is not None
    text = render_spec(why.spec, title="B", intake_assumptions=[], research_note="r")
    assert "Why 26 criteria: Two file formats." in text


def test_criteria_the_user_did_not_ask_for_are_counted() -> None:
    criteria = [
        *_criteria(2),
        {"id": "C3", "text": "Stops at 1 GB.", "check": "test", "source": "research"},
        {"id": "C4", "text": "No `eval`.", "check": "test", "source": "safety", "why": "input"},
    ]
    spec = check_spec(spec_submission(criteria=criteria)).spec
    assert spec is not None
    assert [c.cid for c in spec.not_asked()] == ["C3", "C4"]
    assert spec.criteria[3].source is Source.SAFETY
    assert spec_from_json(spec_to_json(spec)) == spec


def test_a_stored_spec_from_before_the_new_rules_still_loads() -> None:
    old = '{"goals": ["g"], "criteria": [{"id": "C1", "text": "Fast.", "check": "test"}]}'
    spec = spec_from_json(old)
    assert spec.criteria[0].source is Source.BRIEF


# ------------------------------------------------------------------ design (FR-45, FR-46)


def test_a_good_design_passes() -> None:
    got = _design()
    assert got.ok, got.problems
    assert got.design is not None and got.design.chosen().simplest


def test_every_criterion_appears_and_only_exceptions_are_named() -> None:
    got = _design()
    assert got.design is not None
    assert [f.criterion for f in got.design.options[1].fit] == list(CRITERIA)
    sub = design_submission()
    sub["options"][1]["unmet"] = ["C9"]
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("unknown criteria" in p for p in got.problems)
    sub["options"][1]["unmet"] = ["C2"]
    sub["options"][1]["fit_notes"] = ""
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("must say why C2" in p for p in got.problems)


def test_exactly_one_simplest_option_is_required() -> None:
    sub = design_submission()
    sub["options"][0]["simplest"] = False
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("simplest" in p for p in got.problems)
    sub["options"][0]["simplest"] = sub["options"][1]["simplest"] = True
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("simplest" in p for p in got.problems)


def test_the_recommendation_must_meet_every_criterion() -> None:
    sub = design_submission()
    sub["options"][0]["unmet"] = ["C1"]
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("does not meet every criterion" in p for p in got.problems)


def test_links_must_come_from_the_research_brief() -> None:
    sub = design_submission()
    sub["options"][1]["packages"][0]["source"] = "https://made-up.example.org/"
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("not in the research brief" in p for p in got.problems)
    sub["options"][1]["packages"][0].pop("source")
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("needs a `source` link" in p for p in got.problems)


def test_without_research_packages_need_no_link_but_links_are_refused() -> None:
    sub = design_submission(rejected=[{"name": "A server", "why": "one user"}])
    sub["options"][1]["packages"][0].pop("source")
    assert check_design(sub, criteria=CRITERIA, research_links=None, languages=("python",)).ok
    sub["options"][1]["links"] = [LINKS[0]]
    got = check_design(sub, criteria=CRITERIA, research_links=None, languages=("python",))
    assert any("research was skipped" in p for p in got.problems)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"language": "rust"}, "language"),
        ({"diagrams": ["not mermaid"]}, "Mermaid"),
        ({"modules": []}, "modules"),
        ({"modules": [{"name": "Core", "package": "a.b", "owns": "x"}]}, "lower-case"),
        ({"modules": [{"name": "core", "package": "a-b", "owns": "x"}]}, "dotted"),
        (
            {"modules": [{"name": "core", "package": "a.b", "owns": "x", "may_import": ["ui"]}]},
            "unknown",
        ),
        (
            {"modules": [{"name": "core", "package": "a.b", "owns": "x", "may_import": ["core"]}]},
            "itself",
        ),
        (
            {"recommendation": {"option": "Nope", "why": "w", "would_change": "c"}},
            "one of the options",
        ),
        ({"interfaces": []}, "interfaces"),
        ({"drivers": []}, "drivers"),
        ({"drivers": ["One user."]}, "driver 1 cites no criterion"),
        ({"drivers": ["Size (C1, C9)."]}, "does not have: ['C9']"),
    ],
)
def test_structure_problems_are_sent_back(changes: dict[str, Any], why: str) -> None:
    got = _design(**changes)
    assert not got.ok and why in " ".join(got.problems)


def test_a_single_option_needs_the_rejected_alternatives() -> None:
    sub = design_submission(rejected=[])
    sub["options"] = sub["options"][:1]
    got = check_design(sub, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert any("rejected alternatives" in p for p in got.problems)


def test_the_architecture_document_shows_the_comparison_rules_and_diagram() -> None:
    design = _design().design
    assert design is not None
    text = render_architecture(design, title="Books")
    assert "### JSON file (simplest)" in text
    assert "- **Fit:** meets every criterion (C1 to C3). fits" in text
    assert "**cli** (`books.cli`): Arguments. May import: `core`." in text
    assert "**core** (`books.core`): Storage. May import: nothing of ours." in text
    assert "```mermaid\nflowchart TD" in text
    assert "- A server: one user" in text
    assert "Criteria that do not shape the design: C3." in text
    assert list(render_decisions(design)) == ["docs/decisions/001-store-as-json.md"]


# ------------------------------------------------------------------ boundary rules


RULES = BoundaryRules(
    (
        ModuleRule("cli", "books.cli", "x", ("core",)),
        ModuleRule("core", "books.core", "x"),
        ModuleRule("store", "books.core.store", "x"),
    )
)


def test_the_longest_package_owns_a_module_and_rules_round_trip() -> None:
    assert RULES.owner("books.core.store.sql") == RULES.modules[2]
    assert RULES.owner("books.core.x") == RULES.modules[1]
    assert RULES.owner("books") is None
    assert BoundaryRules.from_json(RULES.to_json()) == RULES


def test_module_names_come_from_source_roots() -> None:
    assert module_name("src/books/cli.py", ("src",)) == ("books.cli", False)
    assert module_name("src/books/core/__init__.py", ("src",)) == ("books.core", True)
    assert module_name("tests/test_x.py", ("src",)) is None
    assert module_name("src/books/data.json", ("src",)) is None


def _findings(files: dict[str, str]) -> list[str]:
    return [
        f"{f.path}:{f.lineno}"
        for f in check_boundaries(
            {k: v.encode() for k, v in files.items()}, RULES, source_roots=("src",)
        )
    ]


def test_allowed_and_outside_imports_pass() -> None:
    assert (
        _findings(
            {
                "src/books/cli.py": "import json\nfrom books.core import add\nimport books.core\n",
                "src/books/core/__init__.py": "from . import helpers\nfrom .helpers import x\n",
                # the package itself is not a module, so it is unrestricted
                "src/books/__init__.py": "from books import cli, core\n",
                "tests/test_cli.py": "from books.core.store import db\n",
                "src/books/broken.py": "def (:\n",
            }
        )
        == []
    )


@pytest.mark.parametrize(
    "source",
    [
        "from books.cli import main\n",
        "import books.cli\n",
        "from .. import cli\n",
        "from ..cli import main\n",
        "import importlib\nimportlib.import_module('books.cli')\n",
        "__import__('books.cli')\n",
        "from books.core.store import db\n",
    ],
)
def test_crossing_imports_are_found_however_they_are_written(source: str) -> None:
    found = _findings({"src/books/core/logic.py": source})
    assert found and found[0].startswith("src/books/core/logic.py:")


def test_a_relative_import_past_the_top_is_ignored() -> None:
    assert _findings({"src/books/core/logic.py": "from .... import far\n"}) == []


def test_modules_others_import_need_listed_interfaces() -> None:
    got = _design(interfaces=["cli.main(argv) -> int"])
    assert any("lists nothing for ['core']" in p for p in got.problems)
    assert _design(interfaces=["core: add(title, author) -> None"]).ok
    assert _design(interfaces=["books.core.add(title, author) -> None"]).ok


def test_two_diagrams_that_show_every_module_are_required() -> None:
    got = _design(diagrams=["flowchart TD\n  cli --> core"])
    assert any("two Mermaid diagrams" in p for p in got.problems)
    got = _design(diagrams=["flowchart TD\n  cli --> x", "sequenceDiagram\n  a->>b: c"])
    assert any("no diagram shows the modules ['core']" in p for p in got.problems)


def test_at_least_one_decision_record_is_required() -> None:
    got = _design(decisions=[])
    assert any("`decisions` is empty" in p for p in got.problems)


def test_overlong_text_is_reported_with_its_length_not_as_missing() -> None:
    """A trial design sent a 2,951-character `data_and_errors` four times and was told
    it was missing each time; the check must say what is actually wrong."""
    assert _design(data_and_errors="x" * 2_900).ok
    got = _design(data_and_errors="x" * 4_001)
    assert "`data_and_errors` is 4001 characters; shorten it to at most 4000" in got.problems
    assert not any("missing" in p for p in got.problems)
    absent = design_submission()
    absent.pop("data_and_errors")
    found = check_design(absent, criteria=CRITERIA, research_links=LINKS, languages=("python",))
    assert "`data_and_errors` is missing" in found.problems
    long_spec = check_spec(
        spec_submission(
            criteria=[{"id": "C1", "text": "y" * 900, "check": "test", "source": "brief"}]
        )
    )
    assert "C1: `text` is 900 characters; shorten it to at most 800" in long_spec.problems


def test_a_large_spec_is_built_in_milestones_each_criterion_once() -> None:
    from ark.domain.spec import MILESTONE_MAX, Milestone

    many = _criteria(MILESTONE_MAX + 1)
    reason = {"size_reason": "Two file formats."}
    missing = check_spec(spec_submission(criteria=many, **reason))
    assert any("need `milestones`" in p for p in missing.problems)
    half = [f"C{i}" for i in range(1, 14)]
    rest = [f"C{i}" for i in range(14, MILESTONE_MAX + 2)]
    bad = check_spec(
        spec_submission(
            criteria=many,
            milestones=[{"name": "A", "criteria": [*half, "C99"]}, {"name": "B", "criteria": half}],
            **reason,
        )
    )
    assert "milestone 1 names C99, which is not a criterion" in bad.problems
    assert "C1 is in both 'A' and 'B'" in bad.problems
    assert any(p.startswith("no milestone has C14") for p in bad.problems)
    good = check_spec(
        spec_submission(
            criteria=many,
            milestones=[{"name": "A", "criteria": half}, {"name": "B", "criteria": rest}],
            **reason,
        )
    )
    assert good.ok and good.spec is not None
    assert good.spec.milestone_list() == (Milestone("A", tuple(half)), Milestone("B", tuple(rest)))
    assert spec_from_json(spec_to_json(good.spec)) == good.spec
    text = render_spec(good.spec, title="B", intake_assumptions=[], research_note="r")
    assert "1. **A**: C1, C2" in text


def test_a_small_spec_is_one_milestone() -> None:
    spec = check_spec(spec_submission()).spec
    assert spec is not None and spec.milestones == ()
    assert [m.criteria for m in spec.milestone_list()] == [spec.ids()]
