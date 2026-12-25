"""The plan session's tool schema and prompt (S4.4; PRD FR-07, FR-53; ADR-019).

The lead proposes tasks; ARK's code checks them (`domain/plan.py`), decides
the build order, routes each task and estimates the usage. The prompt says so,
so the lead spends its effort on what only it can do: splitting the work,
writing exact interfaces and self-contained worker instructions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ark.agent.direction import UNTRUSTED_NOTE, untrusted
from ark.agent.prompt import PromptParts, build_session_prompt
from ark.domain.plan import ACCEPTANCE_DIR
from ark.domain.spec import BROWSER_KINDS

SUBMIT_PLAN = "submit_plan"

_TEXTS = {"type": "array", "items": {"type": "string"}}

PLAN_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "description": "As many as the spec needs. ARK orders them by depends_on.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "T1, T2, ..."},
                    "title": {"type": "string"},
                    "goal": {"type": "string", "description": "One sentence."},
                    "criteria": {**_TEXTS, "description": "Spec criteria ids, like C3."},
                    "depends_on": {**_TEXTS, "description": "Task ids."},
                    "write_set": {
                        **_TEXTS,
                        "description": "Every file the task may create or change. No tests.",
                    },
                    "provides": {
                        "type": "array",
                        "description": "Per source file, a stub of the public names "
                        "later tasks use, in the project's language (see the rules).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "file": {"type": "string"},
                                "stub": {"type": "string"},
                            },
                            "required": ["file", "stub"],
                        },
                    },
                    "uses": {
                        **_TEXTS,
                        "description": "Dotted names earlier tasks provide (pkg.module.name).",
                    },
                    "mark": {"type": "string", "enum": ["routine", "hard"]},
                    "mark_reason": {"type": "string"},
                    "refactor": {"type": "boolean"},
                    "instructions": {
                        "type": "string",
                        "description": "The worker's complete brief. At most 4,000 characters.",
                    },
                    "skills": {
                        "type": "array",
                        "description": "The build skills this task's worker loads, best first.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "reason": {"type": "string", "description": "One line."},
                            },
                            "required": ["name", "reason"],
                        },
                    },
                },
                "required": [
                    "id",
                    "title",
                    "goal",
                    "criteria",
                    "depends_on",
                    "write_set",
                    "provides",
                    "uses",
                    "mark",
                    "mark_reason",
                    "instructions",
                ],
            },
        },
        "packages": {
            "type": "array",
            "description": "Direct third-party packages: only the approved design's.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "version": {"type": "string", "description": "==2.14.0, >=2.14 or >=2.14,<3"},
                    "purpose": {"type": "string"},
                },
                "required": ["name", "version", "purpose"],
            },
        },
        "notes": {"type": "string", "description": "Anything the user must know. Optional."},
        "scripts": {
            "type": "object",
            "description": "Console commands to install: name -> 'pkg.module:function'. "
            "Optional; ARK writes them into pyproject.toml.",
            "additionalProperties": {"type": "string"},
        },
    },
    "required": ["tasks", "packages"],
}

_PLAN_RULES = f"""\
You plan the build of one project in ARK. Your only output is the plan, sent
with `{SUBMIT_PLAN}`; ARK checks it in code and tells you what to fix. The user
approves it at the plan gate. Each task is then built by one model session that
sees only its own instructions, the design, the exact signatures it uses and a
snapshot of the code.

- Cover every spec criterion with at least one task, and name only real ids.
- As many tasks as the spec needs, each small: usually one to three files.
  ARK orders them by `depends_on` and rejects cycles.
- `provides`: for each source file, a Python stub of the public names later
  tasks use, with full type hints and `...` bodies (classes with their fields
  and method signatures). ARK reads the signatures from your stub and later
  checks the built code has exactly them.
- `uses`: the dotted names (pkg.module.name) the task needs from earlier tasks.
  Each must be provided by a task in its `depends_on` chain, and the module
  rules of the approved design must allow the import.
- `write_set`: the exact files the task may create or change, inside the
  design's modules. Never tests: ARK's test session writes acceptance tests
  under `{ACCEPTANCE_DIR}/` before each task, and they are protected. Never
  `pyproject.toml`, `requirements.txt` or other config, and no `__init__.py`
  unless the task provides names in it: ARK's scaffold creates those.
- Mark each task `routine` or `hard` with a reason. Hard: needs judgement the
  instructions cannot carry. A later task may extend a file an earlier task
  wrote; ARK checks that the earlier names stay exactly as declared.
- `instructions`: the goal, the files, the signatures to implement, the exact
  values the spec pins and the edge cases that matter. Self-contained: a
  capable engineer who never saw the spec writes exactly one reasonable thing.
- `packages`: only the approved design's third-party packages, with versions.
- A console command (a `[project.scripts]` entry) goes in `scripts`, pointing at a
  function a task provides: pyproject.toml is ARK's, never a task's.
- `skills`: per task, the build skills its worker should load, from the list
  ARK gives below, best first, each with a one-line reason: 5 to 7, or all of
  them when fewer than 5 are listed. The first three load in full; the rest
  the worker loads when it needs them. ARK adds the skills the user requires,
  and gives tasks it routes to the light worker no others. With no build
  skills listed, leave `skills` out.
- ARK computes the usage estimate; do not.
"""


_PY_STUBS = """- `provides`: for each source file, a Python stub of the public names later
  tasks use, with full type hints and `...` bodies (classes with their fields
  and method signatures). ARK reads the signatures from your stub and later
  checks the built code has exactly them."""
_TS_STUBS = """- `provides`: for each source file (`src/<module>/<file>.ts`), a TypeScript
  stub of the exported names later tasks use, as declarations ending in `;`
  with full types and no bodies: `export function add(a: number, b: number):
  number;`, `export interface Book { title: string; }`, `export type Sort =
  "title" | "author";`, and classes with typed fields and method signatures
  (`export class Store { readonly path: string; constructor(path: string);
  get(key: string): string | undefined; }`). No `enum`, `namespace` or
  parameter properties. ARK reads the signatures from your stub and later
  checks the built code has exactly them. `uses` names are dotted:
  `src/books/core.ts`'s `add` is `books.core.add`."""
_PY_FILES = """  `pyproject.toml`, `requirements.txt` or other config, and no `__init__.py`
  unless the task provides names in it: ARK's scaffold creates those."""
_TS_FILES = """  `package.json`, `tsconfig.json`, `biome.json` or other config: ARK's
  scaffold writes those. Import project files with their `.ts` extension."""


_GO_STUBS = """- `provides`: for each source file (`src/<package>/<file>.go`), a Go stub
  of the exported names later tasks use: the `package` clause (the folder's
  name), then declarations with no bodies: `func Sum(xs []float64) float64`,
  methods with their receiver (`func (s *Shelf) Add(title string) error`),
  `type Shelf struct { Books []string }`, and `const`/`var` with their type.
  Exported names are capitalised. ARK reads the signatures from your stub and
  later checks the built code has exactly them. `uses` names are dotted:
  `src/books/core/`'s `Sum` is `books.core.Sum`, a method `books.core.Shelf.Add`."""
_GO_FILES = """  `go.mod` or other config: ARK's scaffold writes those. Import project
  packages as `<module>/src/<package path>`."""


_RUST_STUBS = """- `provides`: for each module file (`src/<module path>.rs`, for example
  `src/books/core.rs`), a Rust stub of the public items later tasks use, with
  each function's signature ending in `;` and no body: `pub fn sum(xs:
  &[f64]) -> f64;`, `pub struct Shelf { pub books: Vec<String> }`, `pub enum
  Sort { Title, Author }`, and methods inside `impl Shelf { pub fn add(&mut
  self, title: &str) -> Result<(), String>; }`. ARK reads the signatures from
  your stub and later checks the built code has exactly them. `uses` names are
  dotted: `src/books/core.rs`'s `sum` is `books.core.sum`, a method
  `books.core.Shelf.add`."""
_RUST_FILES = """  `Cargo.toml`, `src/lib.rs` or the `mod.rs` files: ARK's scaffold declares
  every design module (`pub mod ...`). Use them as `crate::books::core`."""


_TOFU_STUBS = """- `provides`: for each module file (`src/<module>/main.tf`, for example
  `src/storage/main.tf`), a stub of the module's interface: its `variable`
  blocks (each with `type` and `description`, and a `default` if optional) and
  its `output` blocks (each with a `description` and `value = null`). No
  resources, locals or `validation` blocks: they are the task's work. ARK
  reads the interface from your stub and later checks the built module has
  exactly it. `uses` names are dotted: `storage.var.name`,
  `storage.output.bucket_name`."""
_TOFU_FILES = """  `versions.tf`: ARK's, pinning the providers (`hashicorp/aws`,
  `hashicorp/random`). A module uses a sibling as `source = "../network"`."""


def plan_rules_for(language: str) -> str:
    """The plan rules with the language's stub and file conventions (B4, B9a, B9b, B9d)."""
    if language == "terraform":
        return _PLAN_RULES.replace(_PY_STUBS, _TOFU_STUBS).replace(_PY_FILES, _TOFU_FILES)
    if language == "rust":
        return _PLAN_RULES.replace(_PY_STUBS, _RUST_STUBS).replace(_PY_FILES, _RUST_FILES)
    if language == "go":
        return _PLAN_RULES.replace(_PY_STUBS, _GO_STUBS).replace(_PY_FILES, _GO_FILES)
    if language != "typescript":
        return _PLAN_RULES
    return _PLAN_RULES.replace(_PY_STUBS, _TS_STUBS).replace(_PY_FILES, _TS_FILES)


#: B5a: an API's criteria are tested over HTTP, so the server comes first.
API_PLAN_RULES = """This project is an HTTP API, and every criterion is tested by calling the
running server over HTTP. So the first task that owns a criterion builds the
server with its first routes, and later tasks add routes or behaviour to it.
A task that only builds a part with no route (storage, say) owns no criterion;
put it before the task that serves it."""


#: B5b: a web app's criteria are tested in a browser, so the server and first page come first.
WEB_PLAN_RULES = """This project is a web app, and every criterion is tested in a real browser
against the running server. So the first task that owns a criterion builds the
server and the first page, and later tasks add pages or behaviour to it. A task
that only builds a part with no page (storage, say) owns no criterion; put it
before the task that shows it. `tests/acceptance/ark_web.*` is ARK's helper;
no task writes it."""


#: B9c: a pipeline's and a tool's criteria are tested by running it whole.
DATA_PLAN_RULES = """This project is a data pipeline, and every criterion is tested by running
the whole pipeline on small input files. So the first task that owns a
criterion builds the pipeline end to end (read, transform, write) for its
first records, and later tasks add rules, formats or checks to it."""
SECURITY_PLAN_RULES = """This project is a security tool, and every criterion is tested by running
its checks on files the test writes. So the first task that owns a criterion
builds the command end to end with its first check and the report, and later
tasks add checks to it."""


#: B10b: a desktop app's criteria are tested through its window.
DESKTOP_PLAN_RULES = """This project is a desktop app, and every criterion is tested through its
window's widgets. So the first task that owns a criterion builds the window
(`make_app`) with its first controls, and later tasks add controls or
behaviour to it. `tests/acceptance/ark_desktop.py` is ARK's helper; no task
writes it."""


#: B11: a model's criteria are tested on its metrics, so it works end to end first.
ML_PLAN_RULES = """This project is machine learning. Every quality criterion is tested by
training and evaluating the model, so the first task builds the whole path
(load and split the data, train a simple model, evaluate it) and later tasks
improve the model or add uses of it."""


def plan_prompt(
    *,
    title: str,
    spec: str,
    architecture: str,
    pack_guidance: str,
    skills_section: str,
    change_notes: Sequence[str] = (),
    previous_plan: str = "",
    check_problems: Sequence[str] = (),
    milestone_note: str = "",
    build_skills: Sequence[tuple[str, str, bool]] = (),
    language: str = "python",
    kind: str = "",
) -> str:
    """The plan session's prompt.

    - `change_notes`: what the user asked to change at the plan gate.
    - `previous_plan` with `check_problems`: a draft an earlier session left
      when it ran out of submissions; continue it instead of starting again.
    """
    parts = [
        f"Project: {title}. Source lives under `src/`.",
        *([API_PLAN_RULES] if kind == "http_api" else []),
        *([WEB_PLAN_RULES] if kind in BROWSER_KINDS else []),
        *([DATA_PLAN_RULES] if kind == "data_pipeline" else []),
        *([DESKTOP_PLAN_RULES] if kind == "desktop_app" else []),
        *([ML_PLAN_RULES] if kind == "ml_model" else []),
        *([SECURITY_PLAN_RULES] if kind == "security_tool" else []),
        "The approved spec:\n" + spec,
        "The approved architecture:\n" + architecture,
        UNTRUSTED_NOTE,
    ]
    if milestone_note:
        parts.insert(0, milestone_note)
    if build_skills:
        parts.append(
            "Build skills the user enabled (assign them per task in `skills`):\n"
            + "\n".join(
                f"- {name}{' (required: ARK always adds it)' if required else ''}: {summary}"
                for name, summary, required in build_skills
            )
        )
    if change_notes:
        parts.append(
            "At the plan gate the user asked for these changes:\n"
            + untrusted("user notes", "\n".join(f"- {n}" for n in change_notes if n))
        )
    if previous_plan:
        intro = (
            "An earlier plan session ran out of submissions. ARK kept its last draft and "
            "its checks still found these problems. Fix them; resend only the top-level "
            "fields you change:\n" + "\n".join(f"- {p}" for p in check_problems)
            if check_problems
            else "The previous plan, to revise:"
        )
        parts += [intro, "The draft (JSON):\n" + untrusted("previous plan", previous_plan)]
    return build_session_prompt(
        PromptParts(
            system_rules=plan_rules_for(language),
            tools_summary=f"- {SUBMIT_PLAN}: send the plan. ARK replies with problems or "
            "'Accepted'.\n- load_skill / read_skill_file: read an assigned skill.",
            pack_guidance=pack_guidance,
            skills_summary=skills_section,
            task_brief="\n\n".join(parts),
            design_and_ledger="",
            snapshot_text="",
            conversation="",
        )
    )


__all__ = ["PLAN_SCHEMA", "SUBMIT_PLAN", "plan_prompt", "plan_rules_for"]
