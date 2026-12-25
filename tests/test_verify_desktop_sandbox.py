"""Real `sbx` sandbox test for B10b: a Tk app's tests run on a virtual display, offline.

Debian's Tk and Xvfb (the pack's desktop lock) are unpacked offline by
`verify_commit`; Xvfb's fixed `xkbcomp` folder is relocated. The test opens the
app's window through ARK's helper (`display()`), presses its button and reads
its label. Excluded from the default `tools/check.py` suite; run with
`-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.browser import desktop_kit
from ark.verify.verifier import VerificationVerdict, verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"
PACK = load_pack(REPO / "packs" / "python")

pytestmark = pytest.mark.sandbox

APP = b'''"""A counter window on Tk."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk


@dataclass
class App:
    count: ttk.Label
    add_button: ttk.Button
    amount: ttk.Entry
    status: ttk.Label


def make_app(root: tk.Tk) -> App:
    """Build the window on `root`; nothing runs until the caller's mainloop."""
    root.title("Count")
    total = tk.IntVar(master=root, value=0)
    count = ttk.Label(root, textvariable=total)
    amount = ttk.Entry(root)
    amount.insert(0, "1")
    status = ttk.Label(root, text="")

    def add() -> None:
        try:
            total.set(total.get() + int(amount.get()))
            status.configure(text="")
        except ValueError:
            status.configure(text="Enter a whole number")

    add_button = ttk.Button(root, text="Add", command=add)
    for widget in (count, amount, add_button, status):
        widget.pack()
    return App(count, add_button, amount, status)


def main() -> None:
    root = tk.Tk()
    make_app(root)
    root.mainloop()


def hello() -> str:
    return "ok"


__all__ = ["App", "hello", "main", "make_app"]
'''

TEST = b'''"""The window adds what is typed, and reports bad input in the window."""

from __future__ import annotations

import tkinter as tk

from ark_desktop import display

from app import make_app


def test_c1_add_counts_up() -> None:
    with display():
        root = tk.Tk()
        try:
            app = make_app(root)
            app.add_button.invoke()
            app.add_button.invoke()
            root.update()
            assert str(app.count.cget("text")) == "2"
        finally:
            root.destroy()


def test_c2_bad_input_is_reported() -> None:
    with display():
        root = tk.Tk()
        try:
            app = make_app(root)
            app.amount.delete(0, "end")
            app.amount.insert(0, "two")
            app.add_button.invoke()
            root.update()
            assert str(app.status.cget("text")) == "Enter a whole number"
            assert str(app.count.cget("text")) == "0"
        finally:
            root.destroy()
'''
IDS = [
    "tests/acceptance/test_t1.py::test_c1_add_counts_up",
    "tests/acceptance/test_t1.py::test_c2_bad_input_is_reported",
]


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


def verify(provider: SbxSandboxProvider, app: bytes) -> VerificationVerdict:
    files = {
        **{k: v for k, v in materialize_template(PACK).items() if not k.startswith("tests/")},
        "src/app/__init__.py": app,
        "tests/acceptance/test_t1.py": TEST,
        "tests/acceptance/ark_desktop.py": (
            REPO / "packs/python/desktop/ark_desktop.py.tmpl"
        ).read_bytes(),
    }
    return verify_commit(
        pack=PACK,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=files,
        run_id=RunId("desktop-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=IDS,
        timeout_s=240,
        browser=desktop_kit(PACK),
    )


def show(verdict: VerificationVerdict) -> object:
    return (
        [(s.stage, s.status, s.summary, (s.stdout + s.stderr)[-1500:]) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )


def test_a_tk_app_runs_on_the_virtual_display(provider: SbxSandboxProvider) -> None:
    verdict = verify(provider, APP)
    assert verdict.overall == "passed", show(verdict)


def test_a_wrong_window_fails_its_test(provider: SbxSandboxProvider) -> None:
    broken = APP.replace(b"total.get() + int(amount.get())", b"total.get() + 2 * int(amount.get())")
    verdict = verify(provider, broken)
    results = verdict.junit_results or {}
    assert verdict.overall == "failed", show(verdict)
    key = "tests.acceptance.test_t1::"
    assert results[key + "test_c1_add_counts_up"][0] is False, results
    assert results[key + "test_c2_bad_input_is_reported"][0] is True, results
