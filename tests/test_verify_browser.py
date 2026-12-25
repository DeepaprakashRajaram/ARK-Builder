"""B5b: the pinned browser, its driver, and web app test checks."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
from pathlib import Path
from typing import Any

import pytest

from ark.agent.acceptance import tests_prompt as make_tests_prompt
from ark.agent.direction import WEB_DESIGN_RULES, design_prompt
from ark.agent.plan import WEB_PLAN_RULES, plan_prompt
from ark.app import acceptance_tests as at
from ark.app.build_stage import pack_commands_guidance, web_helper_files
from ark.app.handover import BROWSER_SETUP
from ark.domain.intake import SupportedScope
from ark.domain.values import Command, ExecResult, Exited
from ark.verify import load_pack
from ark.verify.browser import (
    AXE_FILE,
    DRIVER_DIR,
    LAUNCHER,
    TOOLS_NODE,
    BrowserKit,
    deliver_browser,
    fetch_browser,
    install_browser,
    parse_browser_lock,
    with_browser,
)
from ark.verify.pack import PackError

ROOT = Path(__file__).resolve().parents[1]
PY = load_pack(ROOT / "packs" / "python")
TS = load_pack(ROOT / "packs" / "typescript")


def lock(tmp_path: Path, **override: Any) -> Path:
    data = b"deb-bytes"
    entry = {
        "name": "libfoo1",
        "version": "1.0-1",
        "url": "https://deb.debian.org/debian/pool/main/f/foo/libfoo1_1.0-1_amd64.deb",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        **override,
    }
    path = tmp_path / "browser-lock.json"
    path.write_text(json.dumps({"packages": [entry]}), encoding="utf-8")
    return path


# ------------------------------------------------------------------ the lock


def test_both_packs_lock_the_same_debian_browser() -> None:
    assert PY.browser_lock is not None and TS.browser_lock is not None
    py = parse_browser_lock(PY.browser_lock)
    assert py == parse_browser_lock(TS.browser_lock)
    names = {p.name for p in py}
    assert {"chromium-headless-shell", "libnss3", "fonts-dejavu-core"} <= names
    assert "libc6" not in names and "libllvm19" not in names  # the kit's own; GPU only


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"url": "https://evil.example/libfoo1.deb"}, "Debian's own hosts"),
        ({"url": "http://deb.debian.org/debian/pool/libfoo1.deb"}, "Debian's own hosts"),
        ({"url": "https://deb.debian.org/debian/pool/libfoo1.tar"}, "Debian's own hosts"),
        ({"sha256": "abc"}, "sha256"),
        ({"name": "Bad Name"}, "bad package entry"),
        ({"size": "1"}, "bad package entry"),
    ],
)
def test_unsafe_browser_lock_entries_are_refused(
    tmp_path: Path, override: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(PackError, match=fragment):
        parse_browser_lock(lock(tmp_path, **override))


class Resp:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self, n: int = -1) -> bytes:
        del n
        return self.data

    def __enter__(self) -> Resp:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_a_browser_package_is_fetched_once_and_checked_every_time(tmp_path: Path) -> None:
    calls: list[str] = []

    def opener(req: Any, timeout_s: float) -> Resp:
        del timeout_s
        calls.append(req.full_url)
        return Resp(b"deb-bytes")

    path = lock(tmp_path)
    (deb,) = fetch_browser(path, tmp_path / "cache", url_opener=opener)
    fetch_browser(path, tmp_path / "cache", url_opener=opener)
    assert len(calls) == 1 and deb.read_bytes() == b"deb-bytes"
    deb.write_bytes(b"changed")
    with pytest.raises(PackError, match="does not match"):
        fetch_browser(path, tmp_path / "cache", url_opener=opener)


def test_a_download_that_does_not_match_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PackError, match="does not match its sha256"):
        fetch_browser(lock(tmp_path), tmp_path / "c", url_opener=lambda r, t: Resp(b"other"))


# ------------------------------------------------------------------ the sandbox side


class Box:
    def __init__(self) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.puts: list[bytes] = []

    def put(self, archive: bytes) -> None:
        self.puts.append(archive)

    def exec(self, cmd: Command) -> ExecResult:
        self.commands.append(cmd.argv)
        return Exited(0, "", "")


def test_the_browser_is_unpacked_with_dpkg_deb_and_no_maintainer_script(tmp_path: Path) -> None:
    deb = tmp_path / "libfoo1_x.deb"
    deb.write_bytes(b"deb")
    box = Box()
    deliver_browser((deb,), box)  # type: ignore[arg-type]
    script = box.commands[-1][-1]
    assert "dpkg-deb -x" in script and "dpkg -i" not in script and "apt" not in script
    with tarfile.open(fileobj=io.BytesIO(box.puts[0])) as tf:
        launcher = tf.extractfile(".ark-browser-staging.tmp/chromium")
        assert launcher is not None
        text = launcher.read().decode()
    assert "--no-sandbox" in text and "--disable-gpu" in text and "LD_LIBRARY_PATH" in text


def test_the_python_driver_goes_to_its_own_folder(tmp_path: Path) -> None:
    wheel = tmp_path / "playwright.whl"
    wheel.write_bytes(b"w")
    assert PY.browser_requirements is not None
    box = Box()
    install_browser(PY, BrowserKit((), (wheel,), PY.browser_requirements), box)  # type: ignore[arg-type]
    pip = next(c[-1] for c in box.commands if "pip install" in c[-1])
    assert f"--target {DRIVER_DIR}" in pip and "--target /tmp/ark-tools" not in pip
    assert "--require-hashes" in pip and "--no-index" in pip


def test_check_commands_get_the_browser_settings() -> None:
    py = with_browser(PY.commands["test"], PY)
    assert py[:4] == (
        "env",
        f"ARK_BROWSER={LAUNCHER}",
        f"ARK_AXE={AXE_FILE}",
        f"PLAYWRIGHT_NODEJS_PATH={TOOLS_NODE}",
    )
    assert any(v.startswith(f"PYTHONPATH={DRIVER_DIR}:/tmp/ark-tools") for v in py)
    assert py[-3:] == ("-m", "pytest", "-q")
    ts = with_browser(TS.commands["test"], TS)
    assert ts == ("env", f"ARK_BROWSER={LAUNCHER}", f"ARK_AXE={AXE_FILE}", *TS.commands["test"][1:])
    assert with_browser(("tsc", "-p", "x"), TS)[-3:] == ("tsc", "-p", "x")


def test_the_worker_sees_the_same_browser_settings_only_for_web_apps() -> None:
    assert "ARK_BROWSER" in pack_commands_guidance(PY, browser=True)
    assert "ARK_BROWSER" not in pack_commands_guidance(PY)


def test_each_pack_has_a_page_check_helper_for_web_app_tests() -> None:
    assert list(web_helper_files(PY)) == ["tests/acceptance/ark_web.py"]
    assert list(web_helper_files(TS)) == ["tests/acceptance/ark_web.ts"]
    assert set(BROWSER_SETUP) == set(web_helper_files(PY)) | set(web_helper_files(TS))
    for text in (*web_helper_files(PY).values(), *web_helper_files(TS).values()):
        assert b"ARK_BROWSER" in text and b"ARK_AXE" in text
        assert b"noqa" not in text and b"biome-ignore" not in text and b"type: ignore" not in text


@pytest.mark.parametrize("missing", ["lock", "driver", "both drivers"])
def test_a_browser_table_needs_a_lock_and_exactly_one_driver(tmp_path: Path, missing: str) -> None:
    dest = tmp_path / "pack"
    shutil.copytree(ROOT / "packs" / "python", dest)
    text = (dest / "pack.toml").read_text(encoding="utf-8")
    if missing == "lock":
        text = text.replace('lock = "browser-lock.json"\n', "")
    elif missing == "driver":
        text = text.replace('requirements = "browser-requirements.txt"\n', "")
    else:
        (dest / "x.json").write_text("{}", encoding="utf-8")
        text = text.replace(
            'requirements = "browser-requirements.txt"\n',
            'requirements = "browser-requirements.txt"\nnpm_lock = "x.json"\n',
        )
    (dest / "pack.toml").write_text(text, encoding="utf-8")
    with pytest.raises(PackError, match="browser"):
        load_pack(dest)


# ------------------------------------------------------------------ web app tests

PY_WEB = """
from ark_web import check_page, launch
from playwright.sync_api import sync_playwright

def test_c1_add() -> None:
    with sync_playwright() as p:
        browser = launch(p)
        page = browser.new_page()
        page.goto("http://127.0.0.1:8000/")
        check_page(page)
"""


def test_a_web_test_that_opens_and_checks_each_page_passes() -> None:
    assert at.web_problems(PY_WEB, "python") == []
    ts = (
        "const b = await launch(); await page.goto(`http://127.0.0.1:${p}/`); "
        "await checkPage(page);"
    )
    assert at.web_problems(ts, "typescript") == []


@pytest.mark.parametrize(
    ("drop", "fragment"),
    [("check_page(page)", "check_page(page)"), ("launch(p)", "ARK's helper"), ("127.0.0.1", "127")],
)
def test_a_web_test_must_launch_check_and_use_loopback(drop: str, fragment: str) -> None:
    problems = at.web_problems(PY_WEB.replace(drop, "x"), "python")
    assert len(problems) == 1 and fragment in problems[0]


def test_the_browser_driver_may_be_imported_only_by_web_app_tests() -> None:
    import ast
    from dataclasses import replace

    from tests.test_app_ts_tests import view as ts_view

    plain = replace(ts_view(), task=replace(ts_view().task, language="python"))  # type: ignore[type-var, attr-defined]
    tree = ast.parse(PY_WEB)
    py_imports = at._import_problems  # pyright: ignore[reportPrivateUsage]
    ts_imports = at._ts_import_problems  # pyright: ignore[reportPrivateUsage]
    assert py_imports(tree, plain)  # type: ignore[arg-type]
    assert not py_imports(tree, replace(plain, web=True))  # type: ignore[arg-type]
    tsv = ts_view()
    # Each import alone, so one cannot hide the other.
    for code in (
        'import { checkPage, launch } from "./ark_web.ts";\n',
        'import { chromium } from "playwright-core";\n',
    ):
        assert ts_imports(code, tsv), code  # type: ignore[arg-type]
        assert not ts_imports(code, replace(tsv, web=True)), code  # type: ignore[arg-type]


def test_the_web_rules_reach_design_plan_and_tests_only_for_web_apps() -> None:
    def design(kind: str) -> str:
        return design_prompt(
            title="todo",
            spec="s",
            research="",
            scope=SupportedScope({"web_app": "web app"}, ("python",)),
            language="python",
            pack_guidance="",
            skills_section="",
            kind=kind,
        )

    def plan(kind: str) -> str:
        return plan_prompt(
            title="t", spec="s", architecture="a", pack_guidance="", skills_section="", kind=kind
        )

    def prompt_for_tests(web: bool) -> str:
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
            web=web,
        )

    assert WEB_DESIGN_RULES in design("web_app") and WEB_DESIGN_RULES not in design("http_api")
    assert WEB_PLAN_RULES in plan("web_app") and WEB_PLAN_RULES not in plan("http_api")
    assert "check_page(page)" in prompt_for_tests(True)
    assert "check_page" not in prompt_for_tests(False)


def test_the_spec_session_knows_a_web_app_is_tested_in_a_browser() -> None:
    from ark.agent.direction import API_SPEC_NOTE, WEB_SPEC_NOTE, spec_prompt

    def spec(kind: str) -> str:
        return spec_prompt(
            title="todo",
            brief="b",
            answers="",
            research="",
            scope=SupportedScope({kind: kind}, ("python",)),
            kind=kind,
            language="python",
            skills_section="",
        )

    assert WEB_SPEC_NOTE in spec("web_app") and API_SPEC_NOTE not in spec("web_app")
    assert API_SPEC_NOTE in spec("http_api")
    assert WEB_SPEC_NOTE not in spec("cli") and API_SPEC_NOTE not in spec("cli")


def test_a_download_larger_than_its_locked_size_is_refused_before_hashing(
    tmp_path: Path,
) -> None:
    # B12: a download never fills the host's memory; a Debian package's lock gives its size.
    with pytest.raises(PackError, match="larger than 9 bytes"):
        fetch_browser(lock(tmp_path), tmp_path / "c", url_opener=lambda r, t: Resp(b"x" * 10))
