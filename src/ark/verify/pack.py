"""Stack pack loader and template materializer (S3.1, ARCHITECTURE §10)."""

from __future__ import annotations

import io
import re
import tarfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

from ark.domain.ports import Sandbox
from ark.domain.values import Command, Exited

_DIGEST_RE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_REQUIRED_COMMANDS = ("install", "build", "lint", "type_check", "test")


class PackError(ValueError):
    """Raised when a stack pack manifest is missing required fields or is invalid."""


#: The vendors' own download hosts, and nothing else.
HOSTS = frozenset(
    {
        "go.dev",
        "dl.google.com",
        "static.rust-lang.org",
        "github.com",  # B9d: OpenTofu's releases (opentofu/opentofu)
        "releases.hashicorp.com",  # B9d: the providers
    }
)
ARCHIVE_SUFFIXES = (".tar.gz", ".tar.xz", ".zip")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")


@dataclass(frozen=True)
class ToolArchive:
    name: str
    url: str
    sha256: str
    guest_dir: str  # where it is unpacked, outside /workspace
    strip: int = 1  # leading path parts to drop (`go/bin/go` -> `bin/go`)

    @property
    def file_name(self) -> str:
        suffix = next(s for s in ARCHIVE_SUFFIXES if self.url.endswith(s))
        return f"{self.name}-{self.sha256[:16]}{suffix}"


def check_archive(tool: ToolArchive) -> None:
    parsed = urlparse(tool.url)
    if not _NAME.fullmatch(tool.name):
        raise PackError(f"toolchain name {tool.name!r} is not allowed")
    if parsed.scheme != "https" or parsed.hostname not in HOSTS:
        raise PackError(f"toolchain {tool.name} must come from a vendor host over https")
    if not tool.url.endswith(ARCHIVE_SUFFIXES):
        raise PackError(f"toolchain {tool.name} must be a .tar.gz, .tar.xz or .zip")
    if not _SHA256.fullmatch(tool.sha256):
        raise PackError(f"toolchain {tool.name} needs a sha256")
    if not tool.guest_dir.startswith("/tmp/") or ".." in tool.guest_dir:  # noqa: S108
        raise PackError(f"toolchain {tool.name} must unpack under /tmp, outside /workspace")
    if not 0 <= tool.strip <= 4:
        raise PackError(f"toolchain {tool.name}: strip must be 0 to 4")


@dataclass(frozen=True)
class StackPack:
    """Validated data-only stack pack definition loaded from `pack.toml`."""

    schema_version: int
    id: str
    name: str
    image_digest: str
    commands: dict[str, tuple[str, ...]]
    registry_domains: tuple[str, ...]
    boundary_check: str
    source_roots: tuple[str, ...]
    template_dir: Path
    template_strip_suffix: str
    ledger_extractor: str
    ledger_extensions: tuple[str, ...]
    guidance_path: Path
    test_result_format: str
    lint_result_format: str
    type_check_result_format: str
    tools_requirements_path: Path | None = None
    tools_guest_dir: str = ""
    tools_guest_requirements: str = ""
    tools_guest_wheels_dir: str = ""
    reserved_modules: tuple[str, ...] = ()
    guard_path: Path | None = None
    guard_module: str = ""
    guard_guest_dir: str = ""
    #: Project kinds this pack builds, id -> name shown to the user (FR-04).
    project_kinds: tuple[tuple[str, str], ...] = ()
    #: Design vetting (S4.3): target Python, months until a package counts as
    #: stale, and removed standard-library modules (module -> version).
    #: The built project's own packages (B1): see `[packages]` in pack.toml.
    packages_lockfile: str = ""
    packages_guest_dir: str = ""
    packages_guest_wheels_dir: str = ""
    packages_guest_requirements: str = ""
    packages_guest_report: str = ""
    packages_resolve: tuple[str, ...] = ()
    packages_install: tuple[str, ...] = ()
    vetting_target_python: str = ""
    vetting_stale_after_months: int = 24
    vetting_removed_modules: tuple[tuple[str, str], ...] = ()
    #: B3: the commands the handover README gives the user, in order (name, command).
    #: They are the user's equivalents of `commands`, which only work in ARK's sandbox.
    handover_commands: tuple[tuple[str, str], ...] = ()
    #: B4: the language the pack builds; picks the test runner, readers and placeholders.
    language: str = "python"
    #: B4: npm tool packages locked by integrity, unpacked offline under this directory.
    npm_tools_lock: Path | None = None
    npm_tools_guest_dir: str = ""
    #: B4b: how the project's own packages are resolved and installed: "pip" or "npm".
    packages_format: str = "pip"
    #: B4b: the directory holding `node` from the tools wheel (npm resolves with it).
    npm_node_bin: str = ""
    #: B4b: the registry vetting reads facts from, as named to the user.
    vetting_registry: str = "PyPI"
    #: B5b: the browser for web app tests (Debian packages) and its Playwright driver:
    #: a hash-pinned wheel lock (Python) or an integrity-pinned npm lock (TypeScript).
    browser_lock: Path | None = None
    browser_requirements: Path | None = None
    browser_npm_lock: Path | None = None
    #: B5b: axe-core (npm lock format), for the accessibility check on every page.
    browser_assets: Path | None = None
    #: B5b: ARK's page-check helper, written into a web app's tests at scaffold.
    browser_helper: Path | None = None
    #: B10b: Debian's Tk and Xvfb for a desktop app's tests, and ARK's display helper.
    desktop_lock: Path | None = None
    desktop_helper: Path | None = None
    #: B9: vendor toolchain archives (Go), fetched by sha256 and unpacked offline.
    toolchains: tuple[ToolArchive, ...] = ()

    @property
    def tofu_tests(self) -> bool:
        return self.test_result_format == "tofu_test_json"

    @property
    def rust_tests(self) -> bool:
        return self.test_result_format == "rust_test_text"

    @property
    def go_tests(self) -> bool:
        return self.test_result_format == "go_test_json"

    @property
    def node_tests(self) -> bool:
        return self.test_result_format == "node_junit"


#: Each format the verifier can read, by stage (B4).
KNOWN_FORMATS = {
    "test_result": (
        "pytest_stdout",
        "node_junit",
        "go_test_json",
        "rust_test_text",
        "tofu_test_json",
    ),
    "lint_result": ("ruff_text", "biome_json", "go_lint", "rust_lint", "tofu_fmt"),
    "type_check_result": (
        "basedpyright_text",
        "tsc_text",
        "go_build",
        "rust_check",
        "tofu_validate",
    ),
}
LANGUAGES = ("python", "typescript", "go", "rust", "terraform")


def _as_table(raw: object, name: str) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise PackError(f"pack.toml section [{name}] must be a table")
    out: dict[str, object] = {}
    for k, v in cast(dict[object, object], raw).items():
        if isinstance(k, str):
            out[k] = v
    return out


def _as_list(raw: object, field: str) -> list[object]:
    if not isinstance(raw, list):
        raise PackError(f"pack {field} must be a list")
    return list(cast(list[object], raw))


def _as_str_list(raw: object, field: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise PackError(f"pack.toml field {field!r} must be a list of strings")
    items: list[str] = []
    for item in cast(list[object], raw):
        if not isinstance(item, str) or not item:
            raise PackError(f"pack.toml field {field!r} must contain non-empty strings")
        items.append(item)
    return tuple(items)


def _as_str(raw: object, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise PackError(f"pack.toml field {field!r} must be a non-empty string")
    return raw.strip()


def _is_workspace_path(path: str) -> bool:
    return path == "/workspace" or path.startswith("/workspace/")


def _check_guest_dir(label: str, gpath: str) -> None:
    if not gpath.startswith("/") or _is_workspace_path(gpath):
        raise PackError(f"pack {label} must be an absolute path outside /workspace: {gpath!r}")


def _split_env(argv: tuple[str, ...]) -> tuple[dict[str, str], tuple[str, ...]]:
    """Split a leading `env VAR=value ...` prefix from the program and its arguments."""
    if not argv or argv[0] != "env":
        return {}, argv
    env: dict[str, str] = {}
    rest = list(argv[1:])
    while rest and "=" in rest[0] and not rest[0].startswith("-"):
        key, value = rest.pop(0).split("=", 1)
        env[key] = value
    return env, tuple(rest)


def _validate_command(cmd_name: str, argv: tuple[str, ...]) -> None:
    """Reject commands that would let files in /workspace shadow ARK's tools (S3.3)."""
    env, program = _split_env(argv)
    if not program:
        raise PackError(f"pack command {cmd_name!r} has no program")
    exe = program[0].rsplit("/", 1)[-1]
    if exe.startswith("python") and (len(program) < 2 or program[1] not in ("-P", "-I")):
        raise PackError(
            f"pack command {cmd_name!r} must run Python with -P (or -I) so /workspace is "
            "never put on sys.path"
        )
    pythonpath = env.get("PYTHONPATH")
    if pythonpath is not None:
        seen_workspace = False
        for entry in pythonpath.split(":"):
            if _is_workspace_path(entry):
                seen_workspace = True
            elif seen_workspace:
                raise PackError(
                    f"pack command {cmd_name!r} PYTHONPATH lists {entry!r} after a /workspace "
                    "entry; ARK tool paths must come first"
                )


def load_pack(pack_dir: Path) -> StackPack:
    """Load and strictly validate `<pack_dir>/pack.toml`."""
    manifest = pack_dir / "pack.toml"
    if not manifest.is_file():
        raise PackError(f"pack manifest not found: {manifest}")
    try:
        raw = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PackError(f"failed to read {manifest}: {exc}") from exc

    schema_version = raw.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        raise PackError(f"unsupported pack schema_version: {schema_version!r}")

    pack_id = _as_str(raw.get("id"), "id")
    name = _as_str(raw.get("name"), "name")
    image_digest = _as_str(raw.get("image_digest"), "image_digest")
    if not _DIGEST_RE.fullmatch(image_digest):
        raise PackError(f"pack image_digest must be pinned by @sha256:<64 hex>: {image_digest!r}")

    cmd_table = _as_table(raw.get("commands"), "commands")
    commands: dict[str, tuple[str, ...]] = {}
    for cmd_name in _REQUIRED_COMMANDS:
        commands[cmd_name] = _as_str_list(cmd_table.get(cmd_name), f"commands.{cmd_name}")
        _validate_command(cmd_name, commands[cmd_name])

    fmt_table = _as_table(raw.get("formats"), "formats")
    test_fmt = _as_str(fmt_table.get("test_result"), "formats.test_result")
    lint_fmt = _as_str(fmt_table.get("lint_result"), "formats.lint_result")
    type_fmt = _as_str(fmt_table.get("type_check_result"), "formats.type_check_result")
    language = raw.get("language", "python")
    if language not in LANGUAGES:
        raise PackError(f"pack language is not one ARK builds: {language!r}")

    npm_lock: Path | None = None
    npm_guest = ""
    if "npm_tools" in raw:
        npm_table = _as_table(raw.get("npm_tools"), "npm_tools")
        lock_rel = _as_str(npm_table.get("lock"), "npm_tools.lock")
        npm_lock = (pack_dir / lock_rel).resolve()
        if not npm_lock.is_relative_to(pack_dir.resolve()) or not npm_lock.is_file():
            raise PackError(f"pack npm_tools.lock not found inside the pack: {lock_rel!r}")
        npm_guest = _as_str(npm_table.get("guest_dir"), "npm_tools.guest_dir")
        if not npm_guest.startswith("/tmp/"):  # noqa: S108
            raise PackError("pack npm_tools.guest_dir must be under /tmp, outside /workspace")

    browser: dict[str, Path | None] = {
        "lock": None,
        "requirements": None,
        "npm_lock": None,
        "assets": None,
        "helper": None,
    }
    if "browser" in raw:
        # B5b: Debian's headless Chromium and the pack's Playwright driver, all hash-pinned.
        table = _as_table(raw.get("browser"), "browser")
        for key in browser:
            if key not in table:
                continue
            rel = _as_str(table.get(key), f"browser.{key}")
            found = (pack_dir / rel).resolve()
            if not found.is_relative_to(pack_dir.resolve()) or not found.is_file():
                raise PackError(f"pack browser.{key} not found inside the pack: {rel!r}")
            browser[key] = found
        if browser["lock"] is None:
            raise PackError("pack [browser] needs a lock")
        if (browser["requirements"] is None) == (browser["npm_lock"] is None):
            raise PackError("pack [browser] needs exactly one driver: requirements or npm_lock")

    desktop: dict[str, Path | None] = {"lock": None, "helper": None}
    if "desktop" in raw:
        table = _as_table(raw.get("desktop"), "desktop")
        for key in desktop:
            rel = _as_str(table.get(key), f"desktop.{key}")
            found = (pack_dir / rel).resolve()
            if not found.is_relative_to(pack_dir.resolve()) or not found.is_file():
                raise PackError(f"pack desktop.{key} not found inside the pack: {rel!r}")
            desktop[key] = found

    toolchains: list[ToolArchive] = []
    for n, item in enumerate(_as_list(raw.get("toolchains", []), "toolchains")):
        # B9: vendor toolchain archives (Go, Rust), pinned by sha256 and unpacked offline.
        table = _as_table(item, f"toolchains[{n}]")
        strip = table.get("strip", 1)
        tool = ToolArchive(
            _as_str(table.get("name"), "toolchains.name"),
            _as_str(table.get("url"), "toolchains.url"),
            _as_str(table.get("sha256"), "toolchains.sha256"),
            _as_str(table.get("guest_dir"), "toolchains.guest_dir"),
            strip if isinstance(strip, int) and not isinstance(strip, bool) else -1,
        )
        check_archive(tool)
        toolchains.append(tool)

    net_table = _as_table(raw.get("network"), "network")
    registry_domains = _as_str_list(net_table.get("registry_domains"), "network.registry_domains")

    bnd_table = _as_table(raw.get("boundaries"), "boundaries")
    boundary_check = _as_str(bnd_table.get("check"), "boundaries.check")
    source_roots = _as_str_list(bnd_table.get("source_roots"), "boundaries.source_roots")

    pack_root = pack_dir.resolve()
    tmpl_table = _as_table(raw.get("template"), "template")
    tmpl_rel = _as_str(tmpl_table.get("dir"), "template.dir")
    strip_suffix = tmpl_table.get("strip_suffix", "")
    if not isinstance(strip_suffix, str):
        raise PackError("pack.toml field 'template.strip_suffix' must be a string")
    template_dir = (pack_dir / tmpl_rel).resolve()
    if not template_dir.is_relative_to(pack_root):
        raise PackError(f"pack template.dir escapes pack directory: {tmpl_rel!r}")
    if not template_dir.is_dir():
        raise PackError(f"pack template directory not found: {template_dir}")

    ledger_table = _as_table(raw.get("ledger"), "ledger")
    ledger_extractor = _as_str(ledger_table.get("extractor"), "ledger.extractor")
    ledger_extensions = _as_str_list(ledger_table.get("extensions"), "ledger.extensions")

    guidance_table = _as_table(raw.get("guidance"), "guidance")
    guidance_rel = _as_str(guidance_table.get("file"), "guidance.file")
    guidance_path = (pack_dir / guidance_rel).resolve()
    if not guidance_path.is_relative_to(pack_root):
        raise PackError(f"pack guidance.file escapes pack directory: {guidance_rel!r}")
    if not guidance_path.is_file():
        raise PackError(f"pack guidance file not found: {guidance_path}")

    tools_requirements_path: Path | None = None
    tools_guest_dir = ""
    tools_guest_requirements = ""
    tools_guest_wheels_dir = ""
    reserved_modules: tuple[str, ...] = ()
    if "tools" in raw:
        tools_table = _as_table(raw.get("tools"), "tools")
        req_rel = _as_str(tools_table.get("requirements"), "tools.requirements")
        req_path = (pack_dir / req_rel).resolve()
        if not req_path.is_relative_to(pack_root):
            raise PackError(f"pack tools.requirements escapes pack directory: {req_rel!r}")
        if not req_path.is_file():
            raise PackError(f"pack tools.requirements file not found: {req_path}")
        tools_requirements_path = req_path
        tools_guest_dir = _as_str(tools_table.get("guest_dir"), "tools.guest_dir")
        tools_guest_requirements = _as_str(
            tools_table.get("guest_requirements"), "tools.guest_requirements"
        )
        tools_guest_wheels_dir = _as_str(
            tools_table.get("guest_wheels_dir"), "tools.guest_wheels_dir"
        )
        for label, gpath in (
            ("tools.guest_dir", tools_guest_dir),
            ("tools.guest_requirements", tools_guest_requirements),
            ("tools.guest_wheels_dir", tools_guest_wheels_dir),
        ):
            _check_guest_dir(label, gpath)
        if "reserved_modules" in tools_table:
            reserved_modules = _as_str_list(
                tools_table.get("reserved_modules"), "tools.reserved_modules"
            )

    packages_lockfile = ""
    packages_dirs = {
        "guest_dir": "",
        "guest_wheels_dir": "",
        "guest_requirements": "",
        "guest_report": "",
    }
    packages_resolve: tuple[str, ...] = ()
    packages_install: tuple[str, ...] = ()
    packages_format = "pip"
    npm_node_bin = ""
    if "packages" in raw:
        table = _as_table(raw.get("packages"), "packages")
        packages_format = _as_str(table.get("format", "pip"), "packages.format")
        packages_lockfile = _as_str(table.get("lockfile"), "packages.lockfile")
        if packages_format == "npm":
            # B4b: npm's own lock; ARK resolves with npm and unpacks the tarballs itself.
            if packages_lockfile != "package-lock.json":
                raise PackError("an npm pack's packages.lockfile must be package-lock.json")
            npm_node_bin = _as_str(table.get("node_bin"), "packages.node_bin")
            _check_guest_dir("packages.node_bin", npm_node_bin)
        elif packages_format != "pip":
            raise PackError(f"packages.format must be pip or npm: {packages_format!r}")
        else:
            if (
                "/" in packages_lockfile
                or "\\" in packages_lockfile
                or not packages_lockfile.endswith(".lock")
            ):
                raise PackError(
                    f"packages.lockfile must be a file name ending in .lock: {packages_lockfile!r}"
                )
            for key in packages_dirs:
                value = _as_str(table.get(key), f"packages.{key}")
                _check_guest_dir(f"packages.{key}", value)
                packages_dirs[key] = value
            packages_resolve = _as_str_list(table.get("resolve"), "packages.resolve")
            packages_install = _as_str_list(table.get("install"), "packages.install")
            _validate_command("packages.resolve", packages_resolve)
            _validate_command("packages.install", packages_install)

    guard_path: Path | None = None
    guard_module = ""
    guard_guest_dir = ""
    if "guard" in raw:
        guard_table = _as_table(raw.get("guard"), "guard")
        guard_rel = _as_str(guard_table.get("file"), "guard.file")
        guard_path = (pack_dir / guard_rel).resolve()
        if not guard_path.is_relative_to(pack_root):
            raise PackError(f"pack guard.file escapes pack directory: {guard_rel!r}")
        if not guard_path.is_file():
            raise PackError(f"pack guard file not found: {guard_path}")
        guard_module = _as_str(guard_table.get("module"), "guard.module")
        if not guard_module.isidentifier():
            raise PackError(f"pack guard.module must be a Python identifier: {guard_module!r}")
        guard_guest_dir = _as_str(guard_table.get("guest_dir"), "guard.guest_dir")
        _check_guest_dir("guard.guest_dir", guard_guest_dir)
        test_env, _ = _split_env(commands["test"])
        if guard_guest_dir not in test_env.get("PYTHONPATH", "").split(":"):
            raise PackError("pack commands.test PYTHONPATH must include guard.guest_dir")

    project_kinds: tuple[tuple[str, str], ...] = ()
    if "project" in raw:
        kinds_table = _as_table(
            _as_table(raw.get("project"), "project").get("kinds"), "project.kinds"
        )
        for kind_id, kind_name in kinds_table.items():
            if not _KIND_RE.fullmatch(kind_id):
                raise PackError(f"pack project kind id is not allowed: {kind_id!r}")
            project_kinds += ((kind_id, _as_str(kind_name, f"project.kinds.{kind_id}")),)

    handover_commands: tuple[tuple[str, str], ...] = ()
    if "handover" in raw:
        handover = _as_table(raw.get("handover"), "handover")
        steps = _as_table(handover.get("commands"), "handover.commands")
        for step, command in steps.items():
            text = _as_str(command, f"handover.commands.{step}")
            if not text.strip() or "\n" in text:
                raise PackError(f"pack handover command {step!r} must be one line")
            handover_commands += ((step, text),)

    target_python, stale_months, removed, registry = "", 24, (), "PyPI"
    if "vetting" in raw:
        vetting = _as_table(raw.get("vetting"), "vetting")
        registry = _as_str(vetting.get("registry", "PyPI"), "vetting.registry")
        if registry not in ("PyPI", "npm"):
            raise PackError(f"pack vetting.registry must be PyPI or npm: {registry!r}")
        target_python, stale_months, removed = _vetting(vetting, needs_python=registry == "PyPI")

    for key, value in (("test_result", test_fmt), ("lint_result", lint_fmt)):
        if value not in KNOWN_FORMATS[key]:
            raise PackError(f"pack formats.{key} is not one ARK reads: {value!r}")
    if type_fmt not in KNOWN_FORMATS["type_check_result"]:
        raise PackError(f"pack formats.type_check_result is not one ARK reads: {type_fmt!r}")
    return StackPack(
        schema_version=schema_version,
        id=pack_id,
        name=name,
        image_digest=image_digest,
        commands=commands,
        registry_domains=registry_domains,
        boundary_check=boundary_check,
        source_roots=source_roots,
        template_dir=template_dir,
        template_strip_suffix=strip_suffix,
        ledger_extractor=ledger_extractor,
        ledger_extensions=ledger_extensions,
        guidance_path=guidance_path,
        test_result_format=test_fmt,
        lint_result_format=lint_fmt,
        type_check_result_format=type_fmt,
        tools_requirements_path=tools_requirements_path,
        tools_guest_dir=tools_guest_dir,
        tools_guest_requirements=tools_guest_requirements,
        tools_guest_wheels_dir=tools_guest_wheels_dir,
        reserved_modules=reserved_modules,
        guard_path=guard_path,
        guard_module=guard_module,
        guard_guest_dir=guard_guest_dir,
        project_kinds=project_kinds,
        vetting_target_python=target_python,
        packages_lockfile=packages_lockfile,
        packages_guest_dir=packages_dirs["guest_dir"],
        packages_guest_wheels_dir=packages_dirs["guest_wheels_dir"],
        packages_guest_requirements=packages_dirs["guest_requirements"],
        packages_guest_report=packages_dirs["guest_report"],
        packages_resolve=packages_resolve,
        packages_install=packages_install,
        packages_format=packages_format,
        npm_node_bin=npm_node_bin,
        vetting_registry=registry,
        vetting_stale_after_months=stale_months,
        vetting_removed_modules=removed,
        handover_commands=handover_commands,
        language=str(language),
        npm_tools_lock=npm_lock,
        browser_lock=browser["lock"],
        browser_requirements=browser["requirements"],
        browser_npm_lock=browser["npm_lock"],
        browser_assets=browser["assets"],
        browser_helper=browser["helper"],
        desktop_lock=desktop["lock"],
        desktop_helper=desktop["helper"],
        toolchains=tuple(toolchains),
        npm_tools_guest_dir=npm_guest,
    )


_VERSION_RE = re.compile(r"^3\.\d{1,2}$")


def _vetting(
    table: dict[str, object], *, needs_python: bool = True
) -> tuple[str, int, tuple[tuple[str, str], ...]]:
    target = (
        _as_str(table.get("target_python"), "vetting.target_python")
        if needs_python or "target_python" in table
        else ""
    )
    if needs_python and not _VERSION_RE.fullmatch(target):
        raise PackError(f"pack vetting.target_python must look like 3.13: {target!r}")
    months = table.get("stale_after_months", 24)
    if isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= 240:
        raise PackError(f"pack vetting.stale_after_months must be 1 to 240: {months!r}")
    removed: list[tuple[str, str]] = []
    if "removed_modules" in table:
        for module, version in _as_table(table.get("removed_modules"), "removed_modules").items():
            ver = _as_str(version, f"vetting.removed_modules.{module}")
            if not module.isidentifier() or not _VERSION_RE.fullmatch(ver):
                raise PackError(f"pack vetting.removed_modules entry is not allowed: {module!r}")
            removed.append((module, ver))
    return target, months, tuple(removed)


def materialize_template(pack: StackPack) -> dict[str, bytes]:
    """Return `{workspace_rel_path: bytes}` for the pack's empty project template."""
    files: dict[str, bytes] = {}
    suffix = pack.template_strip_suffix
    tmpl_root = pack.template_dir.resolve()
    for path in sorted(pack.template_dir.rglob("*")):
        if path.is_symlink():
            raise PackError(f"symlinks are not allowed in pack template: {path}")
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(tmpl_root):
            raise PackError(f"pack template file escapes template dir: {path}")
        rel = path.relative_to(pack.template_dir).as_posix()
        if suffix and rel.endswith(suffix):
            rel = rel[: -len(suffix)]
        if not rel or rel.endswith("/"):
            raise PackError(f"invalid template target path after stripping suffix: {path}")
        files[rel] = path.read_bytes()
    return files


def deliver_tools_lockfile(pack: StackPack, sandbox: Sandbox) -> None:
    """Deliver `pack`'s tool lockfile to `tools_guest_requirements` outside `/workspace`."""
    if pack.tools_requirements_path is None:
        return
    data = pack.tools_requirements_path.read_bytes()
    staging_name = ".ark-tools-lockfile.tmp"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo(name=staging_name)
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    res = sandbox.exec(
        Command(
            argv=("mv", f"/workspace/{staging_name}", pack.tools_guest_requirements),
            timeout_s=30,
        )
    )
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(
            f"failed to move tools lockfile to {pack.tools_guest_requirements!r}: {res}"
        )


__all__ = [
    "ARCHIVE_SUFFIXES",
    "HOSTS",
    "KNOWN_FORMATS",
    "LANGUAGES",
    "PackError",
    "StackPack",
    "ToolArchive",
    "check_archive",
    "deliver_tools_lockfile",
    "load_pack",
    "materialize_template",
]
