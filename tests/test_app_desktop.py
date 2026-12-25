"""B10b: desktop apps on Tk, tested on a virtual display."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ark.agent.acceptance import tests_prompt as make_tests_prompt
from ark.agent.direction import (
    DESKTOP_DESIGN_RULES,
    DESKTOP_SPEC_NOTE,
    design_prompt,
    spec_prompt,
)
from ark.agent.plan import DESKTOP_PLAN_RULES, plan_prompt
from ark.agent.research import scope_prompt
from ark.app import acceptance_tests as at
from ark.app.acceptance_tests import desktop_problems
from ark.app.build_stage import desktop_helper_files, web_helper_files
from ark.app.scaffold import ui_helpers
from ark.domain.intake import SupportedScope
from ark.domain.plan import Mark, PlanTask
from ark.domain.spec import check_spec, safety_problems
from ark.domain.values import Command, Exited
from ark.verify import load_pack
from ark.verify.browser import (
    _RELOCATE_XKBCOMP,  # pyright: ignore[reportPrivateUsage]
    DESKTOP_ENV,
    BrowserKit,
    desktop_kit,
    install_browser,
    with_browser,
)
from ark.verify.pack import PackError

ROOT = Path(__file__).resolve().parents[1]
PY = load_pack(ROOT / "packs" / "python")
SCOPE = SupportedScope({"desktop_app": "desktop app"}, ("python",))


def test_the_python_pack_builds_desktop_apps_with_its_kit() -> None:
    assert dict(PY.project_kinds)["desktop_app"] == "desktop app (Tk)"
    assert PY.desktop_lock is not None and PY.desktop_lock.name == "desktop-lock.json"
    assert "desktop_app" not in dict(load_pack(ROOT / "packs" / "typescript").project_kinds)
    assert "a windowed app for a computer is `desktop_app`" in scope_prompt("b")
    with pytest.raises(PackError):
        desktop_kit(load_pack(ROOT / "packs" / "go"))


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


def test_a_desktop_spec_needs_its_invalid_input_criterion() -> None:
    problems = safety_problems(spec_of(["the window lists tasks"]), "desktop_app")
    assert len(problems) == 1 and "every desktop app" in problems[0]
    assert safety_problems(spec_of(["an invalid date shows an error"]), "desktop_app") == []


def prompts(kind: str) -> tuple[str, str, str, str]:
    spec = spec_prompt(
        title="t",
        brief="b",
        answers="",
        research="",
        scope=SCOPE,
        kind=kind,
        language="python",
        skills_section="",
    )
    design = design_prompt(
        title="t",
        spec="s",
        research="",
        scope=SCOPE,
        language="python",
        pack_guidance="",
        skills_section="",
        kind=kind,
    )
    plan = plan_prompt(
        title="t", spec="s", architecture="a", pack_guidance="", skills_section="", kind=kind
    )
    tests = make_tests_prompt(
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
        kind=kind,
    )
    return spec, design, plan, tests


def test_the_desktop_rules_reach_a_desktop_apps_sessions_only() -> None:
    spec, design, plan, tests = prompts("desktop_app")
    assert DESKTOP_SPEC_NOTE in spec and DESKTOP_DESIGN_RULES in design
    assert DESKTOP_PLAN_RULES in plan and "with display():" in tests
    other = prompts("cli")
    assert DESKTOP_SPEC_NOTE not in other[0] and DESKTOP_DESIGN_RULES not in other[1]
    assert DESKTOP_PLAN_RULES not in other[2] and "display()" not in other[3]


GOOD = """import tkinter as tk

from ark_desktop import display

from todo.window import make_app


def test_c1_adds() -> None:
    with display():
        root = tk.Tk()
        try:
            make_app(root).add_button.invoke()
        finally:
            root.destroy()
"""


def test_a_desktop_test_runs_on_the_display_and_closes_its_window() -> None:
    assert desktop_problems(GOOD) == []
    assert len(desktop_problems("root = tk.Tk()\n")) == 2
    assert any("mainloop" in p for p in desktop_problems(GOOD + "root.mainloop()\n"))


def view(kind: str) -> Any:
    task = PlanTask(
        tid="T1",
        title="Todo",
        goal="g",
        criteria=("C1",),
        depends_on=(),
        write_set=("src/todo/window.py",),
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
        frozenset({"todo.window.make_app"}),
        frozenset({"todo.window"}),
        frozenset({"todo"}),
        False,
        kind=kind,
    )


def test_only_a_desktop_apps_tests_may_import_the_display_helper() -> None:
    def helper_refused(kind: str) -> bool:
        return any("ark_desktop" in p for p in at.static_problems(GOOD, view(kind)))

    assert not helper_refused("desktop_app") and helper_refused("cli")
    assert not any("display" in p for p in at.static_problems(GOOD, view("desktop_app")))


def test_each_kind_gets_only_its_own_helper_at_scaffold() -> None:
    helpers = {**web_helper_files(PY), **desktop_helper_files(PY)}
    assert set(ui_helpers("desktop_app", helpers)) == {"tests/acceptance/ark_desktop.py"}
    assert set(ui_helpers("web_app", helpers)) == {"tests/acceptance/ark_web.py"}
    assert set(ui_helpers("mobile_app", helpers)) == {"tests/acceptance/ark_web.py"}
    assert ui_helpers("cli", helpers) == {}


def test_a_desktop_command_gets_the_kits_settings_and_not_the_browsers() -> None:
    argv = with_browser(("env", "PYTHONPATH=/tmp/x", "python3", "-m", "pytest"), PY, desktop=True)
    assert argv[0] == "env" and set(DESKTOP_ENV) <= set(argv)
    assert "PYTHONPATH=/tmp/x" in argv and not any(a.startswith("ARK_BROWSER=") for a in argv)
    assert any(a.startswith("ARK_BROWSER=") for a in with_browser(("python3",), PY))


class Recorder:
    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.puts = 0

    def put(self, archive: bytes) -> None:
        del archive
        self.puts += 1

    def exec(self, cmd: Command) -> Exited:
        self.scripts.append(cmd.argv[-1])
        return Exited(0, "", "")


def test_the_desktop_kit_unpacks_relocates_xkbcomp_and_skips_the_browser(tmp_path: Path) -> None:
    deb = tmp_path / "libtk8.6.deb"
    deb.write_bytes(b"not really a deb")
    sandbox = Recorder()
    install_browser(PY, BrowserKit((), desktop=(deb,)), sandbox)  # pyright: ignore[reportArgumentType]
    assert sandbox.puts == 1 and len(sandbox.scripts) == 1
    script = sandbox.scripts[0]
    assert "dpkg-deb -x" in script and "relocate.py" in script
    assert "/tmp/xkb/xkbcomp" in script  # noqa: S108
    assert "chromium" not in script


def test_xvfb_is_relocated_only_when_its_one_xkbcomp_folder_is_found(tmp_path: Path) -> None:
    xvfb = tmp_path / "Xvfb"
    xvfb.write_bytes(b"head\x00-ar2\x00/usr/bin\x00/usr/share/X11/xkb\x00tail")
    run = [sys.executable, "-I", "-c", _RELOCATE_XKBCOMP, str(xvfb)]
    subprocess.run(run, check=True)
    assert b"\x00/tmp/xkb\x00/usr/share/X11/xkb\x00" in xvfb.read_bytes()
    assert subprocess.run(run, capture_output=True).returncode != 0  # nothing left to relocate
