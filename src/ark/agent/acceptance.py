"""The acceptance-test session's tool schema and prompt (S4.4; PRD FR-11).

A lead session, separate from the one that implements the task, writes the
task's acceptance tests. It gets no sandbox of its own: ARK checks each
submission in code, then runs it in a clean sandbox against placeholders made
from the planned stubs, and replies with what happened.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ark.agent.direction import UNTRUSTED_NOTE, untrusted
from ark.agent.prompt import PromptParts, build_session_prompt

SUBMIT_TESTS = "submit_tests"

TESTS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "content": {
            "type": "string",
            "description": "The whole test file. At most 40,000 characters.",
        },
    },
    "required": ["content"],
}

_TESTS_RULES = f"""\
You write the acceptance tests for one task of a project in ARK. Your only
output is one pytest file, sent with `{SUBMIT_TESTS}`. Another session then
implements the task; it can read your tests but never change them, and the
task is accepted only when they pass in a clean offline sandbox.

How ARK checks your file before accepting it:
- Every test function is named `test_c<N>_<what it checks>`, where C<N> is a
  criterion of this task (`test_c3_rejects_empty_title`). Each criterion
  checked by an automated test needs at least one test.
- Import the project only through the names this task provides and the names
  it uses (given below), with exactly those signatures. Plain pytest and the
  standard library otherwise; no plugins, network, real clock or randomness.
- No skips, xfails or lint-suppression comments, and no text that looks like
  a secret: use obviously fake values like "not-a-real-token".
- ARK then runs the tests against placeholders whose bodies raise
  `NotImplementedError`. Every test must fail, and fail because the code is
  missing (NotImplementedError) or an assertion does not hold. A test that
  passes checks nothing; a TypeError, NameError or ImportError means the test
  itself is wrong. ARK replies with the results so you can fix them.
- ARK runs them once more against code that only returns empty values (0, '',
  [], None, False). Each criterion needs a test that fails on that. For a
  criterion about what must NOT happen (no file changed, no network), also
  assert the run did its normal job (its output or exit code), or code that
  does nothing would pass it.
- The file must pass Ruff and strict basedpyright: annotate every parameter,
  fixtures too (`tmp_path: Path`, `capsys: pytest.CaptureFixture[str]`,
  `monkeypatch: pytest.MonkeyPatch`).
"""


_GO_TESTS_RULES = f"""\
You write the acceptance tests for one task of a project in ARK. Your only
output is one Go test file, sent with `{SUBMIT_TESTS}`. Another session then
implements the task; it can read your tests but never change them, and the
task is accepted only when they pass in a clean offline sandbox.

How ARK checks your file before accepting it:
- The file is `package acceptance` (every task's tests share that package)
  and uses Go's `testing` package only: `func TestC<N>_<what>(t *testing.T)`,
  where C<N> is a criterion of this task (`func TestC3_rejects_empty(t
  *testing.T)`). Each criterion checked by an automated test needs at least
  one test. Report a failure with `t.Errorf`/`t.Fatalf` saying what was
  expected and what came.
- Import the project only through the packages and names this task provides
  and uses (given below), with exactly those signatures, as
  `<module>/src/<package path>` (the module is in `go.mod`). The standard
  library otherwise; no network, real clock or randomness.
- No `t.Skip`, no `//nolint`, no empty `if err != nil {{}}`, and no text that
  looks like a secret: use obviously fake values like "not-a-real-token".
- ARK then runs the tests against placeholders that panic with
  "ARK placeholder: not built yet". Every test must fail, and fail because
  the code is missing (that panic) or a check does not hold. A test that
  passes checks nothing; a compile error means the test itself is wrong.
  ARK replies with the results.
- ARK runs them once more against code that only returns zero values (0, "",
  nil, false). Each criterion needs a test that fails on that.
- `go.mod` is ARK's, and no task may change it. The file must pass `gofmt` and
  `go vet`: tabs for indentation, every error checked.
"""


_RUST_TESTS_RULES = f"""\
You write the acceptance tests for one task of a project in ARK. Your only
output is one Rust integration test file, sent with `{SUBMIT_TESTS}`. Another
session then implements the task; it can read your tests but never change
them, and the task is accepted only when they pass in a clean offline sandbox.

How ARK checks your file before accepting it:
- Every test is a top-level `#[test] fn test_c<N>_<what>()`, where C<N> is a
  criterion of this task (`fn test_c3_rejects_empty_title()`). Each criterion
  checked by an automated test needs at least one test. Check with
  `assert!`, `assert_eq!` and `assert_ne!`, with a message saying what was
  expected.
- Use the project only through the names this task provides and uses (given
  below), with exactly those signatures, as `use <crate>::books::core;` (the
  crate is the package name in `Cargo.toml`, `-` written `_`). The standard
  library otherwise; no network, real clock or randomness.
- No `#[ignore]`, no `#[allow(...)]`, no `let _ =` on a result, and no text
  that looks like a secret: use obviously fake values like "not-a-real-token".
- ARK then runs the tests against placeholders whose bodies are
  `todo!("ARK placeholder: not built yet")`. Every test must fail, and fail
  because the code is missing (that panic) or an assertion in your file does
  not hold. A test that passes checks nothing; a compile error or a panic
  inside `src/` means the test itself is wrong. ARK replies with the results.
- ARK runs them once more against code that only returns empty values
  (`Default::default()`, `Ok(...)` of one, `None`). Each criterion needs a test
  that fails on that.
- `Cargo.toml` is ARK's, and no task may change it. The file must pass
  `cargo fmt --check` and `cargo clippy -- -D warnings`.
"""


_TOFU_TESTS_RULES = f"""\
You write the acceptance tests for one task of a project in ARK. Your only
output is one OpenTofu test file (`.tftest.hcl`), sent with `{SUBMIT_TESTS}`.
Another session then builds the task; it can read your tests but never change
them, and the task is accepted only when they pass in a clean offline
sandbox. Nothing is deployed: the tests run against mocked providers.

How ARK checks your file before accepting it:
- Start the file with `mock_provider "aws" {{}}`: the sandbox has no cloud and
  no credentials, and a mock gives every computed attribute a fake value.
- Every test is a `run "test_c<N>_<what>"` block, where C<N> is a criterion of
  this task. Each criterion checked by an automated test needs at least one.
  In each run, test one module: `module {{ source = "./src/<module>" }}`, its
  `variables {{ ... }}`, and `assert {{ condition = ..., error_message = ... }}`
  blocks on its outputs (`output.<name>`) only, never its resources. Keep the
  default `command = apply` (against the mocks) unless a run only checks that
  input is refused: then `command = plan` and `expect_failures = [var.<name>]`.
- Use only the modules this task provides and uses (given below), with
  exactly those variables and outputs. No `override_module`, and no text that
  looks like a secret: use obviously fake values.
- ARK then runs the tests against placeholders whose outputs fail with
  "ARK placeholder: not built yet". Every test must fail, because the code is
  missing or an assertion does not hold. ARK replies with the results.
- ARK runs them once more against outputs that are only `""`. Each criterion
  needs a test that fails on that.
- The file must pass `tofu fmt -check` and `tofu validate`.
"""


_TS_TESTS_RULES = f"""\
You write the acceptance tests for one task of a project in ARK. Your only
output is one TypeScript test file, sent with `{SUBMIT_TESTS}`. Another session
then implements the task; it can read your tests but never change them, and
the task is accepted only when they pass in a clean offline sandbox.

How ARK checks your file before accepting it:
- Use Node's built-in runner only: `import {{ test }} from "node:test"` and
  `import assert from "node:assert/strict"`. No other test framework.
- Every test is `test("test_c<N>_<what it checks>", ...)`, where C<N> is a
  criterion of this task (`test("test_c3_rejects_empty_title", () => ...)`).
  Each criterion checked by an automated test needs at least one test.
- Import the project only through the names this task provides and the names
  it uses (given below), with exactly those signatures, by relative path with
  the `.ts` extension from your file: `tests/acceptance/` to `src/books/core.ts`
  is `"../../src/books/core.ts"`. Node's `node:` modules otherwise; no network,
  real clock or randomness.
- No `test.skip`, `.only`, `.todo` or `{{ skip: true }}`, no `@ts-ignore` or
  `biome-ignore` comments, and no text that looks like a secret: use obviously
  fake values like "not-a-real-token".
- ARK then runs the tests against placeholders that throw
  `Error("ARK placeholder: not built yet")`. Every test must fail, and fail
  because the code is missing (that error) or an assertion does not hold. A
  test that passes checks nothing; a TypeError, ReferenceError or a module
  not found means the test itself is wrong. ARK replies with the results.
- ARK runs them once more against code that only returns empty values (0, "",
  [], {{}}, false, undefined). Each criterion needs a test that fails on that.
  For a criterion about what must NOT happen (no file changed), also assert
  the run did its normal job (its output or exit code).
- `package.json`, `tsconfig.json` and `biome.json` are ARK's, and no task may
  change them. `package.json` lists the check tools (TypeScript, Biome,
  @types/node) under `devDependencies`, and the plan's packages under
  `dependencies`; never assert on either.
- The file must pass Biome's lint and strict `tsc`: type every helper's
  parameters and return value; no `any`. Use `assert.throws`/`assert.rejects`
  for errors and `await` async calls inside `async` tests.
"""


#: B5a: an HTTP API is tested as its users call it, over real HTTP on loopback.
_PY_API_TESTS = """This project is an HTTP API: test it as its users call it. In each test,
start the server with the design's function on `127.0.0.1` and port 0 (in a
thread, or a fixture), call it over HTTP with `urllib.request` or
`http.client`, and stop it in a `finally` or the fixture's teardown. Assert on
the status code and the JSON body. Never call the request handlers directly.
The sandbox has no network: only 127.0.0.1 answers."""
_TS_API_TESTS = """This project is an HTTP API: test it as its users call it. In each test,
start the server with the design's function on `127.0.0.1` and port 0, call it
with `fetch`, and close it in a `finally` (or `after`). Assert on the status
code and the JSON body. Never call the request handlers directly. The sandbox
has no network: only 127.0.0.1 answers."""


#: B5b: a web app is tested in a real browser, through ARK's helper.
_PY_WEB_TESTS = """This project is a web app: test it in a real browser, as its users use it.
In each test, start the server with the design's function on `127.0.0.1` and
port 0 (in a thread, or a fixture), then:
`from playwright.sync_api import sync_playwright` and
`from ark_web import check_page, launch` (ARK's helper beside your file);
`with sync_playwright() as p:` open `browser = launch(p)` and a page, go to
the server's address, and call `check_page(page)` after every page loads
(accessibility and page weight). Find controls by role and name
(`page.get_by_role("button", name="Add")`) or the design's ids, act as the user
(click, fill, press), and assert on the text the page shows. Close the browser
and stop the server in a `finally`. The sandbox has no network: only
127.0.0.1 answers."""
_TS_WEB_TESTS = """This project is a web app: test it in a real browser, as its users use it.
In each test, start the server with the design's function on `127.0.0.1` and
port 0, then `import { checkPage, launch } from "./ark_web.ts";` (ARK's helper
beside your file): `const browser = await launch();`, open a page, go to the
server's address, and `await checkPage(page)` after every page loads
(accessibility and page weight). Find controls by role and name
(`page.getByRole("button", { name: "Add" })`) or the design's ids, act as the
user, and assert on the text the page shows. Close the browser and the server
in a `finally`. The sandbox has no network: only 127.0.0.1 answers."""


#: B9c: a pipeline is tested on files in a temporary folder.
_TEMP_DIR = {
    "python": "pytest's `tmp_path` fixture",
    "typescript": '`fs.mkdtempSync(path.join(os.tmpdir(), "t-"))`',
    "go": "`t.TempDir()`",
    "rust": "a folder under `std::env::temp_dir()` named after the test",
}
_DATA_TESTS = """This project is a data pipeline: test it as it is used. In each test, write
small input files in a temporary folder ({temp}), run the design's pipeline
function on them, then read the output file and assert on its exact content.
Check the safety criteria the same way: run it twice and compare, give it an
empty file, give it a bad record and assert it is reported. The sandbox has
no network."""
_SECURITY_TESTS = """This project is a security tool: test it on inputs you make. Write the files
it checks in a temporary folder ({temp}) and assert on its findings, its
report and its exit code. To test that it finds a secret, build the
secret-looking value from parts when the test runs (`"AKIA" + "Q" * 16`),
never as one literal: ARK refuses a test file with text that looks like a
real secret. The sandbox has no network."""


#: B10a: a mobile app is also tested on a phone, installable and offline.
_PY_MOBILE_TESTS = """It is a mobile app: open every page on a phone with
`page = mobile_page(browser)` (from `ark_web`; 390x844, touch) instead of
`browser.new_page()`, tap with `locator.tap()`, and after the first page loads
call `check_installable(page)` (it also runs `check_page`). For the offline
criterion: load the app once, wait for its service worker
(`page.evaluate("navigator.serviceWorker.ready.then(() => true)")`), then
`page.context.set_offline(True)`, `page.reload()`, and assert it still shows
the app."""
_TS_MOBILE_TESTS = """It is a mobile app: open every page on a phone with
`const page = await mobilePage(browser);` (from `./ark_web.ts`; 390x844, touch)
instead of `browser.newPage()`, tap with `locator.tap()`, and after the first
page loads `await checkInstallable(page)` (it also runs `checkPage`). For the
offline criterion: load the app once, wait for its service worker
(`await page.evaluate(() => navigator.serviceWorker.ready.then(() => true))`),
then `await page.context().setOffline(true)`, `await page.reload()`, and
assert it still shows the app."""


#: B10b: a desktop app is tested through its widgets, on a virtual display.
_PY_DESKTOP_TESTS = """This project is a desktop app: test it through its window. In each test,
`from ark_desktop import display` (ARK's helper beside your file) and
`import tkinter as tk`; inside `with display():` make `root = tk.Tk()`, build
the app with the design's function, and in a `try`/`finally` that ends with
`root.destroy()`: act through the widgets (`app.add_button.invoke()`,
`app.title_entry.insert(0, "Milk")`), call `root.update()`, and assert on what
they show (`app.status.cget("text")`, `app.items.get(0, "end")`). Never call
`mainloop()`. The sandbox has no network."""


#: B11: a model is tested on its metrics, with seeds, on held-out data.
_PY_ML_TESTS = """This project is machine learning. Seed everything (`random_state=0`, a
NumPy `default_rng(0)`). Train on small data (the project's own, or data a
fixture builds), measure the spec's metrics on held-out data the model did
not train on, and assert each threshold the spec gives. For the seed
criterion, train twice with the same seed and assert the same predictions
and metrics. Give `predict` bad input and assert it is refused. Keep each
test under 30 seconds on 4 CPUs. The sandbox has no network: download
nothing. The file passes strict types: give each value from scikit-learn a
type with `typing.cast` (`cast("NDArray[np.float64]", model.predict(x))`)."""


def tests_prompt(
    *,
    title: str,
    task_title: str,
    goal: str,
    instructions: str,
    criteria: Sequence[tuple[str, str]],
    manual: Sequence[str],
    provided: Sequence[str],
    stubs: Mapping[str, str],
    used: Sequence[str],
    test_file: str,
    existing: Mapping[str, str],
    skills_section: str,
    rewrite_problems: Sequence[str] = (),
    language: str = "python",
    http: bool = False,
    web: bool = False,
    kind: str = "",
) -> str:
    parts = [
        f"Project: {title}. Task: {task_title}. Goal: {goal}",
        f"Your file is `{test_file}`.",
        "Criteria to test:\n" + "\n".join(f"- {cid}: {text}" for cid, text in criteria),
    ]
    if manual:
        parts.append("Checked by hand, so no test: " + ", ".join(manual))
    if http:
        parts.append(_TS_API_TESTS if language == "typescript" else _PY_API_TESTS)
    if web:
        parts.append(_TS_WEB_TESTS if language == "typescript" else _PY_WEB_TESTS)
    if kind == "desktop_app":
        parts.append(_PY_DESKTOP_TESTS)
    if kind == "ml_model":
        parts.append(_PY_ML_TESTS)
    if kind == "mobile_app":
        parts.append(_TS_MOBILE_TESTS if language == "typescript" else _PY_MOBILE_TESTS)
    temp = _TEMP_DIR.get(language, _TEMP_DIR["python"])
    if kind == "data_pipeline":
        parts.append(_DATA_TESTS.format(temp=temp))
    elif kind == "security_tool":
        parts.append(_SECURITY_TESTS.format(temp=temp))
    parts.append(
        "Names this task provides (import these):\n" + "\n".join(f"- `{p}`" for p in provided)
        if provided
        else "This task provides no new names; test it through the names it uses."
    )
    for path, stub in stubs.items():
        fence = {"typescript": "typescript", "go": "go", "rust": "rust", "terraform": "hcl"}.get(
            language, "python"
        )
        parts.append(f"Planned stub for `{path}`:\n```{fence}\n{stub}\n```")
    if used:
        parts.append(
            "Names from earlier tasks it uses (verified):\n" + "\n".join(f"- `{u}`" for u in used)
        )
    parts += [
        "The worker's instructions (what the implementation will do):\n" + instructions,
        UNTRUSTED_NOTE,
    ]
    for path, text in existing.items():
        parts.append(f"Current `{path}`:\n" + untrusted(path, text))
    if rewrite_problems:
        parts.append(
            "An earlier test file for this task was rejected for these reasons. Write it again:\n"
            + "\n".join(f"- {p}" for p in rewrite_problems)
        )
    return build_session_prompt(
        PromptParts(
            system_rules=(
                _TOFU_TESTS_RULES
                if language == "terraform"
                else _RUST_TESTS_RULES
                if language == "rust"
                else _GO_TESTS_RULES
                if language == "go"
                else _TS_TESTS_RULES
                if language == "typescript"
                else _TESTS_RULES
            ),
            tools_summary=f"- {SUBMIT_TESTS}: send the test file. ARK checks and runs it, and "
            "replies with problems or 'Accepted'.\n- load_skill / read_skill_file: read an "
            "assigned skill.",
            pack_guidance=(
                "Terraform: tofu test against mocked providers, files in tests/, modules in "
                "src/<module>/."
                if language == "terraform"
                else "Rust: cargo test, one integration test file in tests/, modules under src/."
                if language == "rust"
                else "Go: go test, files in tests/acceptance (package acceptance), packages "
                "under src/."
                if language == "go"
                else "TypeScript: node:test, files under tests/, source under src/, ES modules."
                if language == "typescript"
                else "Python: pytest, files under tests/, source under src/."
            ),
            skills_summary=skills_section,
            task_brief="\n\n".join(parts),
            design_and_ledger="",
            snapshot_text="",
            conversation="",
        )
    )


__all__ = ["SUBMIT_TESTS", "TESTS_SCHEMA", "tests_prompt"]
