"""B10a: mobile apps, built as installable web apps and tested on a phone, offline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ark.agent.acceptance import tests_prompt as make_tests_prompt
from ark.agent.direction import (
    MOBILE_DESIGN_RULES,
    MOBILE_SPEC_NOTE,
    SERVER_SAFETY_NOTE,
    WEB_DESIGN_RULES,
    WEB_SPEC_NOTE,
    design_prompt,
    spec_prompt,
)
from ark.agent.plan import WEB_PLAN_RULES, plan_prompt
from ark.agent.research import scope_prompt
from ark.app import acceptance_tests as at
from ark.app.acceptance_tests import mobile_problems
from ark.domain.intake import SupportedScope
from ark.domain.plan import Mark, PlanTask
from ark.domain.spec import BROWSER_KINDS, WEB_SAFETY, check_spec, safety_problems
from ark.verify import load_pack

ROOT = Path(__file__).resolve().parents[1]
SCOPE = SupportedScope({"mobile_app": "mobile app"}, ("python",))


@pytest.mark.parametrize("pack", ["python", "typescript"])
def test_the_web_packs_build_mobile_apps(pack: str) -> None:
    kinds = dict(load_pack(ROOT / "packs" / pack).project_kinds)
    assert kinds["mobile_app"] == "mobile app (an installable web app)"
    assert "an app for phones is `mobile_app`" in scope_prompt("b")
    assert "mobile_app" in BROWSER_KINDS and "web_app" in BROWSER_KINDS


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


def test_a_mobile_spec_needs_the_server_criteria_and_offline() -> None:
    bare = spec_of(["it lists notes"])
    problems = safety_problems(bare, "mobile_app")
    assert len(problems) == len(WEB_SAFETY) + 1
    assert any("offline" in p for p in problems) and all("every mobile app" in p for p in problems)
    server_only = spec_of(
        [
            "every response sends `X-Content-Type-Options: nosniff`",
            "a body over 1 MB answers 413",
            "bad JSON answers 400",
            "no error response shows a traceback",
        ]
    )
    assert [p for p in safety_problems(server_only, "mobile_app")] == [
        p for p in problems if "offline" in p
    ]
    assert safety_problems(server_only, "web_app") == []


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
        spec="s",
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
        web=kind in BROWSER_KINDS,
        kind=kind,
    )


def test_a_mobile_app_gets_the_web_rules_and_its_own() -> None:
    mobile, web = spec_text("mobile_app"), spec_text("web_app")
    assert WEB_SPEC_NOTE in mobile and SERVER_SAFETY_NOTE in mobile and MOBILE_SPEC_NOTE in mobile
    assert MOBILE_SPEC_NOTE not in web
    assert WEB_DESIGN_RULES in design("mobile_app") and MOBILE_DESIGN_RULES in design("mobile_app")
    assert MOBILE_DESIGN_RULES not in design("web_app")
    assert WEB_PLAN_RULES in plan("mobile_app")
    assert "mobile_page(browser)" in prompt_for_tests("mobile_app")
    assert "mobilePage(browser)" in prompt_for_tests("mobile_app", "typescript")
    assert "mobile_page" not in prompt_for_tests("web_app")


@pytest.mark.parametrize(
    ("language", "good"),
    [
        ("python", "page = mobile_page(browser)\ncheck_installable(page)\n"),
        ("typescript", "const page = await mobilePage(browser);\nawait checkInstallable(page);\n"),
    ],
)
def test_a_mobile_test_opens_a_phone_page_and_checks_the_install(language: str, good: str) -> None:
    assert mobile_problems(good, language) == []
    assert len(mobile_problems("page = browser.new_page()\n", language)) == 2


def view(kind: str) -> Any:
    task = PlanTask(
        tid="T1",
        title="Notes",
        goal="g",
        criteria=("C1",),
        depends_on=(),
        write_set=("src/notes/server.py",),
        provides=(),
        stubs={},
        uses=(),
        mark=Mark.ROUTINE,
        mark_reason="small",
        refactor=False,
        instructions="i",
    )
    return at._TaskView(  # pyright: ignore[reportPrivateUsage]
        task,
        ("C1",),
        (),
        frozenset(),
        frozenset(),
        frozenset({"notes"}),
        False,
        web=True,
        kind=kind,
    )


def test_only_a_mobile_apps_tests_must_use_the_phone() -> None:
    content = "def test_c1_x() -> None:\n    page = browser.new_page()\n"

    def phone_missing(kind: str) -> bool:
        return any("mobile app" in p for p in at.static_problems(content, view(kind)))

    assert phone_missing("mobile_app") and not phone_missing("web_app")


def test_both_helpers_offer_the_phone_and_the_install_check() -> None:
    py = (ROOT / "packs/python/web/ark_web.py.tmpl").read_text(encoding="utf-8")
    ts = (ROOT / "packs/typescript/web/ark_web.ts").read_text(encoding="utf-8")
    for text in (py, ts):
        assert "390" in text and "844" in text and "< 24" in text
        assert "serviceWorker.ready" in text and 'link[rel="manifest"]' in text
        assert "addScriptTag" not in text and "add_script_tag" not in text  # strict CSP allowed
    assert "def mobile_page(" in py and "def check_installable(" in py
    assert (
        "export async function mobilePage(" in ts
        and "export async function checkInstallable(" in ts
    )
