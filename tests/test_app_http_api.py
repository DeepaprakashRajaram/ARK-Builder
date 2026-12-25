"""B5a: HTTP APIs are designed with their routes and tested over real HTTP."""

from __future__ import annotations

from pathlib import Path

import pytest

from ark.agent.acceptance import tests_prompt as make_tests_prompt
from ark.agent.direction import API_DESIGN_RULES, design_prompt
from ark.agent.plan import API_PLAN_RULES, plan_prompt
from ark.app.acceptance_tests import http_problems
from ark.app.intake import scope_from_packs
from ark.domain.intake import SupportedScope

ROOT = Path(__file__).resolve().parents[1]

PY_GOOD = """
import urllib.request
from notes.server import start

def test_c1_create() -> None:
    server = start("127.0.0.1", 0)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/notes") as r:
            assert r.status == 200
    finally:
        server.stop()
"""
PY_DIRECT = """
from notes.server import handle

def test_c1_create() -> None:
    assert handle("GET", "/notes") == (200, [])
"""
TS_GOOD = """
const res = await fetch(`http://127.0.0.1:${port}/notes`);
"""


def test_both_packs_build_http_apis() -> None:
    scope = scope_from_packs(ROOT / "packs")
    assert scope.kinds["http_api"] == "HTTP API"


def test_an_api_test_that_calls_over_loopback_http_passes() -> None:
    assert http_problems(PY_GOOD, "python") == []
    assert http_problems(TS_GOOD, "typescript") == []


def test_an_api_test_that_calls_the_handler_directly_is_refused() -> None:
    problems = http_problems(PY_DIRECT, "python")
    assert any("call it over HTTP" in p for p in problems)
    assert any("127.0.0.1" in p for p in problems)


@pytest.mark.parametrize(
    "content",
    [
        "requests.get('http://example.com/')",  # an HTTP call, but not to loopback
        "server = start('127.0.0.1', 0)",  # loopback, but no HTTP call
    ],
)
def test_both_a_call_and_loopback_are_needed(content: str) -> None:
    assert len(http_problems(content, "python")) == 1


def test_a_typescript_api_test_must_use_fetch() -> None:
    problems = http_problems("const r = handler(req, res); // 127.0.0.1", "typescript")
    assert problems and "`fetch`" in problems[0]


def design(kind: str) -> str:
    return design_prompt(
        title="notes",
        spec="spec",
        research="",
        scope=SupportedScope({"http_api": "HTTP API"}, ("python",)),
        language="python",
        pack_guidance="",
        skills_section="",
        kind=kind,
    )


def plan(kind: str) -> str:
    return plan_prompt(
        title="n", spec="s", architecture="a", pack_guidance="", skills_section="", kind=kind
    )


def prompt_for_tests(*, http: bool, language: str = "python") -> str:
    return make_tests_prompt(
        title="n",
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
        http=http,
        language=language,
    )


def test_the_api_rules_reach_design_plan_and_tests_only_for_apis() -> None:
    assert API_DESIGN_RULES in design("http_api")
    assert API_DESIGN_RULES not in design("cli")
    assert API_PLAN_RULES in plan("http_api")
    assert API_PLAN_RULES not in plan("cli")
    assert "urllib.request" in prompt_for_tests(http=True)
    assert "port 0" not in prompt_for_tests(http=False)
    assert "`fetch`" in prompt_for_tests(http=True, language="typescript")


def test_every_pack_kind_is_one_the_scope_check_can_name() -> None:
    # The B5a trial: a pack kind `api` that the classifier never says was declined.
    from ark.agent.research import _KINDS  # pyright: ignore[reportPrivateUsage]

    scope = scope_from_packs(ROOT / "packs")
    assert set(scope.kinds) <= set(_KINDS)
