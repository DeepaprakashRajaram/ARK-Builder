"""One step of Scaffold, Build or Acceptance, with the wiring they need (S4.5).

`cli/bootstrap.py` builds a `BuildWiring` from real adapters (Git, the
sandbox, the pack's verifier); tests build one from fakes. `stages.next_step`
calls `build_step` for the three states that need a sandbox.
"""

from __future__ import annotations

import re
import shlex
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ark.app.acceptance_tests import pack_fail_first
from ark.app.build import BuildDeps, run_build_step, untar
from ark.app.direction import approved_direction
from ark.app.final_acceptance import run_acceptance
from ark.app.handover import HandoverInfo, run_handover, tool_versions
from ark.app.intake import StageDeps, intake_facts, project_kind
from ark.app.plan import approved_limits
from ark.app.repair import RepairDeps, pack_build_tools, pack_verifier
from ark.app.scaffold import RepoFactory, Resolver, ScaffoldCheck, UntypedFinder, run_scaffold
from ark.app.security_review import ReviewOutcome, run_security_review
from ark.domain.errors import IllegalTransition, StaleState
from ark.domain.ids import CommitId, RunId, StateVersion
from ark.domain.intake import IntakeError
from ark.domain.limits import LimitConfig
from ark.domain.ports import ProjectRepo, SandboxProvider, Store
from ark.domain.run import PauseReason, RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.settings import settings_from
from ark.domain.spec import BROWSER_KINDS
from ark.domain.values import Event, StateChange
from ark.verify import load_pack
from ark.verify.browser import BrowserKit, browser_kit, desktop_kit, with_browser
from ark.verify.npm_packages import MANIFEST, fetch_npm_packages, resolve_npm_in_sandbox
from ark.verify.pack import PackError, StackPack, materialize_template
from ark.verify.project_packages import Resolution, resolve_in_sandbox, untyped_libraries
from ark.verify.verifier import verify_commit
from ark.verify.wheelhouse import fetch_wheelhouse

POINT = 1_000_000

#: The build dependencies for one run's project (it opens that project's repository).
BuildDepsFor = Callable[[StageDeps, RunId], BuildDeps]

SANDBOX_STATES = (RunState.SCAFFOLD, RunState.BUILD, RunState.ACCEPTANCE, RunState.HANDOVER)


@dataclass(frozen=True)
class BuildWiring:
    template: Mapping[str, bytes]
    create_repo: RepoFactory
    check_scaffold: ScaffoldCheck
    build_deps: BuildDepsFor
    resolve: Resolver | None = None
    lock_name: str = "requirements.lock"
    #: B3: the pack's stack name, README commands and tool versions.
    handover: HandoverInfo = field(default_factory=lambda: HandoverInfo("Python", (), ()))
    #: B5b: files a web app's scaffold adds (ARK's page-check helper), by path.
    web_files: Mapping[str, bytes] = field(default_factory=dict[str, bytes])
    #: B11: the untyped modules of a project's locked packages (None: not looked up).
    untyped: UntypedFinder | None = None


def project_dir(stages: StageDeps, run_id: RunId) -> Path:
    project = stages.store.load_run(run_id).project_id
    found = next((p for p in stages.store.list_projects() if p.project_id == project), None)
    if found is None:
        raise IntakeError(f"no project for run {run_id}")
    return Path(found.path)


#: One wiring per pack language (B4), or a single wiring for every run.
Wirings = BuildWiring | Mapping[str, BuildWiring]


def is_desktop_app(stages: StageDeps, run_id: RunId) -> bool:
    """B10b: a desktop app's tests run its window on a virtual display."""
    return project_kind(stages.store.load_events(run_id)) == "desktop_app"


def is_web_app(stages: StageDeps, run_id: RunId) -> bool:
    """The run builds a web app (B5b): its tests need the browser."""
    return project_kind(stages.store.load_events(run_id)) in BROWSER_KINDS


def run_language(stages: StageDeps, run_id: RunId) -> str:
    """The language intake's scope check chose for the run (a pack id)."""
    scope = intake_facts(stages.store.load_events(run_id)).scope
    return scope.language if scope is not None else "python"


def wiring_for(build: Wirings, stages: StageDeps, run_id: RunId) -> BuildWiring:
    """The run's pack wiring: by the run's language when there is one per pack."""
    if isinstance(build, BuildWiring):
        return build
    language = run_language(stages, run_id)
    found = build.get(language)
    if found is None:
        raise IntakeError(f"this ARK has no {language} pack for building")
    return found


def build_step(stages: StageDeps, build: Wirings, run_id: RunId) -> str:
    """Do the next Scaffold, Build or Acceptance step; describe what happened."""
    wiring = wiring_for(build, stages, run_id)
    status = stages.store.load_run(run_id).status
    state = status.state
    if status.pause_reason is PauseReason.PACKAGE_REQUEST and status.paused_from is not None:
        state = status.paused_from
    if state is RunState.SCAFFOLD:
        return run_scaffold(
            stages,
            run_id,
            project_dir=project_dir(stages, run_id),
            template=wiring.template,
            create_repo=wiring.create_repo,
            check=wiring.check_scaffold,
            resolve=wiring.resolve,
            lock_name=wiring.lock_name,
            web_files=wiring.web_files,
            untyped=wiring.untyped,
        ).detail
    deps = wiring.build_deps(stages, run_id)
    if state is RunState.BUILD:
        return run_build_step(deps, run_id).detail
    if state is RunState.ACCEPTANCE:
        return run_acceptance(deps, run_id).detail
    if state is RunState.HANDOVER:
        return run_handover(deps, run_id, wiring.handover).detail
    raise IntakeError(f"no build step in {state.value}")


#: Pauses the user ends with a decision of their own, not a plain resume.
NEEDS_DECISION = (PauseReason.BLOCKED_TASK, PauseReason.DISPUTED_TEST, PauseReason.PACKAGE_REQUEST)


def resume_paused(
    store: Store, run_id: RunId, *, expected_version: StateVersion | None = None
) -> None:
    """Leave a pause after the cause is fixed (a sign-in, a provider outage, the user's pause).

    A blocked task needs skip or unblock, and a disputed test needs a ruling,
    so those pauses are refused here (FR-12, FR-14).
    """
    record = store.load_run(run_id)
    if expected_version is not None and record.version != expected_version:
        raise StaleState("the run changed since this page was shown")
    reason = record.status.pause_reason
    if record.status.state is not RunState.PAUSED or reason is None:
        raise IllegalTransition("run", record.status.state, RunEvent.RESUME, "not paused")
    if reason in NEEDS_DECISION:
        raise IllegalTransition(
            "run", record.status.state, RunEvent.RESUME, f"a {reason.value} pause needs a decision"
        )
    store.append(
        [Event("run.resumed", {"from": str(record.status.paused_from), "reason": reason.value})],
        StateChange(
            run_id=run_id,
            run=apply_run(record.status, RunEvent.RESUME),
            expected_version=record.version,
        ),
    )


def pack_commands_guidance(pack: StackPack, *, browser: bool = False, desktop: bool = False) -> str:
    """The pack's own check commands, as the worker must run them in its sandbox.

    The tools live where the pack installs them (outside the project), so a
    plain `python -m pytest` finds nothing, and the sandbox is offline. With
    `browser` (a web app, B5b), the test and type-check commands carry the
    browser's settings, exactly as ARK runs them.
    """
    lines = [
        f"Stack pack: {pack.name}.",
        "Run the checks exactly as ARK runs them (the tools are already installed):",
    ]
    for stage in ("test", "lint", "type_check"):
        if stage in pack.commands:
            argv = pack.commands[stage]
            if browser and stage in ("test", "type_check"):
                argv = with_browser(argv, pack, desktop=desktop)
            command = " ".join(shlex.quote(a) if " " in a or "&" in a else a for a in argv)
            if stage == "test" and pack.tofu_tests:
                command = f"{command} test -json -no-color"  # B9d: ARK's flags, the same run
            if stage == "test" and pack.rust_tests:
                # ARK adds the flags and the test targets (B9b); this is the same run.
                command = f"{command} test --offline --no-fail-fast --test '*' -- --exact"
            if stage == "test" and pack.go_tests:
                # ARK adds the flags and the packages (B9a); this is the same run.
                command = f"{command} test -json -count=1 ./tests/..."
            if stage == "test" and pack.node_tests:
                # ARK adds the runner's flags and file list (B4); this is the same run.
                hardened = command.replace("env ", "env NODE_OPTIONS= ", 1)
                command = f'{hardened} --test "tests/**/*.test.ts"'
            lines.append(f"- {stage.replace('_', ' ')}: `{command}`")
    lines.append(
        "The sandbox has no network: never install packages; use only the standard library "
        "and the packages the project has locked."
    )
    if pack.node_tests:
        lines.append(
            "Node runs the TypeScript directly (type stripping): import project files with "
            "their `.ts` extension, and use only erasable syntax (no enum or namespace)."
        )
    return "\n".join(lines)


def project_wheels(
    pack: StackPack, files: Mapping[str, bytes], wheelhouse: Path
) -> tuple[Path, ...]:
    """The project's locked packages, fetched and hash-checked on the host (B1); () if none.

    For pip, the wheels. For npm (B4b), the install listing and then the tarballs.
    """
    lock = files.get(pack.packages_lockfile) if pack.packages_lockfile else None
    if lock is None:
        return ()
    if pack.packages_format == "npm":
        return fetch_npm_packages(lock, wheelhouse / "npm-project")
    with tempfile.TemporaryDirectory(prefix="ark-lock-") as tmp:
        path = Path(tmp) / pack.packages_lockfile
        path.write_bytes(lock)
        return tuple(fetch_wheelhouse(path, wheelhouse / "project"))


def pack_build_wiring(
    pack_dir: Path,
    *,
    provider: SandboxProvider,
    open_repo: Callable[[Path], ProjectRepo],
    create_repo: RepoFactory,
    wheelhouse: Path,
) -> BuildWiring:
    """The real wiring from a stack pack: its template, verifier and fail-first runner.

    The pack's tool wheels are fetched, hash-checked, into `wheelhouse` the
    first time a step needs a sandbox, not when ARK starts.
    """
    pack = load_pack(pack_dir)
    requirements = pack.tools_requirements_path
    if requirements is None and not pack.toolchains:
        raise ValueError("the pack has no tools lockfile and no toolchain")
    fetched: list[tuple[Path, ...]] = []

    def tool_wheels() -> tuple[Path, ...]:
        # B9: a pack with a vendor toolchain (Go) may have no Python tool wheels.
        if not fetched:
            fetched.append(
                tuple(fetch_wheelhouse(requirements, wheelhouse)) if requirements else ()
            )
        return fetched[0]

    template = materialize_template(pack)

    def resolve(run_id: RunId, requirements: Sequence[str]) -> Resolution:
        if pack.packages_format == "npm":
            return resolve_npm_in_sandbox(
                pack,
                provider,
                run_id,
                requirements,
                manifest=template.get(MANIFEST, b"{}"),
                tool_wheels=tool_wheels(),
            )
        return resolve_in_sandbox(pack, provider, run_id, requirements)

    def untyped(files: Mapping[str, bytes]) -> list[str]:
        """B11: the locked packages' untyped modules, from their wheels (pip only)."""
        if pack.packages_format == "npm":
            return []
        return untyped_libraries(project_wheels(pack, files, wheelhouse))

    kits: dict[str, BrowserKit] = {}

    def kit(kind: str = "browser") -> BrowserKit:
        if kind not in kits:
            kits[kind] = desktop_kit(pack) if kind == "desktop" else browser_kit(pack, wheelhouse)
        return kits[kind]

    def check_scaffold(files: Mapping[str, bytes]) -> tuple[bool, str]:
        wheels = tool_wheels()
        # A web app's scaffold has ARK's page-check helper, which imports the browser driver.
        web = any(path in files for path in web_helper_files(pack))
        on_desktop = any(path in files for path in desktop_helper_files(pack))
        browser = kit("desktop") if on_desktop else kit() if web else None
        try:
            packages = project_wheels(pack, files, wheelhouse)
        except PackError as exc:
            return False, f"the project's packages could not be fetched: {exc}"
        verdict = verify_commit(
            pack=pack,
            provider=provider,
            commit_id=CommitId("0" * 40),
            files=files,
            run_id=RunId("scaffold-check"),
            wheels=wheels,
            protected_files=None,
            expected_tests=None,
            project_wheels=packages,
            browser=browser,
        )
        if verdict.infra_error:
            return False, f"the sandbox could not run the check: {verdict.infra_error}"
        failed = [f"{s.stage}: {s.summary}" for s in verdict.stages if s.status != "passed"]
        return verdict.overall == "passed", "; ".join(failed) or verdict.overall

    def browser_for(stages: StageDeps, run_id: RunId) -> BrowserKit | None:
        """The browser kit for a web app run (B5b), fetched once; None for other kinds."""
        if pack.desktop_lock is not None and is_desktop_app(stages, run_id):
            return kit("desktop")  # B10b: Tk and a virtual display
        if pack.browser_lock is None or not is_web_app(stages, run_id):
            return None
        return kit()

    def build_deps(stages: StageDeps, run_id: RunId) -> BuildDeps:
        wheels = tool_wheels()
        repo = open_repo(project_dir(stages, run_id))
        packages = project_wheels(pack, untar(repo.archive(repo.tip())), wheelhouse)
        browser = browser_for(stages, run_id)
        # The limits approved with the plan, not a later settings change (SEC-17).
        run_limit, task_limit = approved_limits(stages.store.load_events(run_id))
        repair = RepairDeps(
            store=stages.store,
            sandboxes=provider,
            repo=repo,
            runner_factory=stages.runner_factory,
            verifier=pack_verifier(
                pack=pack,
                provider=provider,
                run_id=run_id,
                wheels=wheels,
                project_wheels=packages,
                browser=browser,
            ),
            limits=LimitConfig(
                run_limit_micropoints=run_limit * POINT,
                task_limit_micropoints=task_limit * POINT,
                session_cap_micropoints=task_limit * POINT // 3,
            ),
            image_digest=pack.image_digest,
            models=stages.models,
            prepare_build=pack_build_tools(pack, wheels, packages, browser),
            skill_library=stages.skill_library,
        )
        fail_first = pack_fail_first(
            pack=pack,
            provider=provider,
            run_id=run_id,
            wheels=wheels,
            project_wheels=packages,
            browser=browser,
        )

        def review(rid: RunId, files: Mapping[str, bytes]) -> ReviewOutcome:
            direction = approved_direction(stages, stages.store.load_events(rid))
            if direction is None:
                return ReviewOutcome(False, "no direction stands", "no direction approval")
            return run_security_review(
                stages, rid, files, direction=direction, fail_first=fail_first
            )

        return BuildDeps(
            stages,
            repair,
            fail_first,
            pack_guidance=pack_commands_guidance(
                pack,
                browser=browser is not None,
                desktop=browser is not None and bool(browser.desktop),
            ),
            resolve=resolve,
            lock_name=pack.packages_lockfile or "requirements.lock",
            security_review=review,
            # B8: the user's worker count (2 by default) from the project page.
            untyped=untyped,
            workers=settings_from(
                stages.store.project_settings(stages.store.load_run(run_id).project_id)
            ).workers,
        )

    return BuildWiring(
        template,
        create_repo,
        check_scaffold,
        build_deps,
        resolve=resolve,
        lock_name=pack.packages_lockfile or "requirements.lock",
        handover=HandoverInfo(
            pack.name,
            pack.handover_commands,
            tool_versions(requirements) if requirements else _toolchain_versions(pack),
        ),
        web_files={**web_helper_files(pack), **desktop_helper_files(pack)},
        untyped=untyped,
    )


def _toolchain_versions(pack: StackPack) -> tuple[tuple[str, str], ...]:
    """(name, version) of each vendor toolchain, from its archive name (`go1.27.5...`)."""
    out: list[tuple[str, str]] = []
    for tool in pack.toolchains:
        found = re.search(r"(\d+\.\d+(?:\.\d+)?)", tool.url.rsplit("/", 1)[-1])
        out.append((tool.name, found.group(1) if found else "pinned"))
    return tuple(out)


def desktop_helper_files(pack: StackPack) -> dict[str, bytes]:
    """ARK's display helper at its place in a desktop app's tests (B10b); {} without one."""
    if pack.desktop_helper is None:
        return {}
    name = pack.desktop_helper.name.removesuffix(".tmpl")  # packs hold no .py files
    return {f"tests/acceptance/{name}": pack.desktop_helper.read_bytes()}


def web_helper_files(pack: StackPack) -> dict[str, bytes]:
    """ARK's page-check helper at its place in a web app's tests (B5b); {} without one."""
    if pack.browser_helper is None:
        return {}
    name = pack.browser_helper.name.removesuffix(".tmpl")  # packs hold no .py files
    return {f"tests/acceptance/{name}": pack.browser_helper.read_bytes()}


__all__ = [
    "SANDBOX_STATES",
    "BuildDepsFor",
    "BuildWiring",
    "Wirings",
    "build_step",
    "desktop_helper_files",
    "pack_build_wiring",
    "pack_commands_guidance",
    "project_dir",
    "project_wheels",
    "resume_paused",
    "run_language",
    "web_helper_files",
    "wiring_for",
]
