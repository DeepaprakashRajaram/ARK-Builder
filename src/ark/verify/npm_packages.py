"""The built project's own npm packages (B4b; ADR-028, SEC-15).

The same steps as B1's Python packages, for npm:

- `resolve_npm_in_sandbox`: a fresh sandbox gets Node and npm from the pack's
  locked tools, then runs `npm install --package-lock-only --ignore-scripts`
  while its network reaches only the npm registry. That reads package metadata
  only: no tarball is unpacked and no package script runs. The network is
  closed again before anything else runs.
- `parse_npm_lock`: the pins (name, version, tarball URL, sha512 integrity) of
  every package the project installs. Anything that is not a registry tarball
  with an integrity is refused. Entries only the check tools need (`dev`) and
  packages for other platforms are not installed.
- `fetch_npm_packages`: on the host, each tarball is downloaded once into a
  cache and checked against its integrity every time it is used.
- `install_npm_packages`: ARK unpacks the tarballs itself into
  `/workspace/node_modules`, at the paths the lock gives, with no network.
  npm's own install never runs. ARK drops `node_modules` from every export.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import urlparse

from ark.domain.ids import RunId
from ark.domain.intake import as_object
from ark.domain.ports import Sandbox, SandboxProvider
from ark.domain.values import AllowDomains, Command, Exited, Offline, SandboxSpec

from .npm_tools import REGISTRY_HOST, NpmTool, fetch_tarballs, unpack_tarballs
from .pack import PackError, StackPack
from .project_packages import PackagePin, Resolution
from .wheelhouse import UrlOpener, deliver_tools
from .wheelhouse import _default_urlopen as default_urlopen  # pyright: ignore[reportPrivateUsage]

NPM_LOCK = "package-lock.json"
MANIFEST = "package.json"
_NAME = re.compile(r"^(@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
#: A semver range: no URL, path, git, alias or tag that could fetch from elsewhere.
_RANGE = re.compile(r"^[0-9A-Za-z.^~<>=|* +-]{1,64}$")
_INTEGRITY = re.compile(r"^sha512-[A-Za-z0-9+/]{86}==$")
_SEGMENT = r"(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*"
_LOCK_PATH = re.compile(rf"^node_modules/{_SEGMENT}(?:/node_modules/{_SEGMENT})*$")
RESOLVE_DIR = "/tmp/ark-resolve"  # noqa: S108 - inside the throwaway sandbox
RESOLVE_TIMEOUT_S = 600
LOCK_CAP_BYTES = 8 * 1024 * 1024
#: The sandbox's platform: optional packages for any other one are not installed.
PLATFORM = ("linux", "x64")


def is_npm_lock(lock_name: str) -> bool:
    return lock_name == NPM_LOCK


def requirement_line(name: str, spec: str) -> str:
    """`name@spec`, the form the resolver takes (`spec` may be empty: any version)."""
    spec = spec.strip()
    return f"{name}@{spec}" if spec else name


def split_requirement(line: str) -> tuple[str, str]:
    """(`name`, `range`) from `name@range`; a scoped name keeps its leading `@`."""
    at = line.find("@", 1)
    if at == -1:
        return line, "*"
    return line[:at], line[at + 1 :] or "*"


def check_requirements(requirements: Sequence[str]) -> str:
    """Why a requirement line is refused, or "" when all are a name and a semver range."""
    for line in requirements:
        name, spec = split_requirement(line)
        if not _NAME.fullmatch(name):
            return f"refused package {line!r}: not an npm package name"
        if not _RANGE.fullmatch(spec):
            return f"refused package {line!r}: give a version or a semver range only"
    return ""


def manifest_with(manifest: bytes, requirements: Sequence[str]) -> bytes:
    """`package.json` with `dependencies` set to exactly `requirements` (sorted)."""
    data = as_object(json.loads(manifest.decode("utf-8")))
    if data is None:
        raise PackError("package.json is not a JSON object")
    deps = dict(sorted(split_requirement(r) for r in requirements))
    out: dict[str, object] = {}
    for key, value in data.items():
        if key == "dependencies":
            continue
        if key == "devDependencies" and deps:
            out["dependencies"] = deps
        out[key] = value
    if deps and "dependencies" not in out:
        out["dependencies"] = deps
    return (json.dumps(out, indent=2) + "\n").encode("utf-8")


def lock_named(lock: str, name: str, requirements: Sequence[str] = ()) -> str:
    """The lock with its root package named `name` (it was resolved before the name was set).

    With `requirements`, the root's `dependencies` are set to the same ranges as
    `package.json`, so `npm ci` on the user's machine finds the two in step.
    """
    data = as_object(json.loads(lock))
    if data is None:
        raise PackError("the npm lock is not a JSON object")
    data["name"] = name
    packages = as_object(data.get("packages"))
    root = as_object(packages.get("")) if packages is not None else None
    if packages is not None and root is not None:
        # `as_object` copies, so the renamed root goes back in explicitly.
        renamed: dict[str, object] = {**root, "name": name}
        if requirements:
            renamed["dependencies"] = dict(sorted(split_requirement(r) for r in requirements))
        packages[""] = renamed
        data["packages"] = packages
    return json.dumps(data, indent=2) + "\n"


def _platform_ok(entry: Mapping[str, object]) -> bool:
    for key, mine in (("os", PLATFORM[0]), ("cpu", PLATFORM[1])):
        allowed = entry.get(key)
        if not isinstance(allowed, list):
            continue
        values = [str(v) for v in allowed]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if f"!{mine}" in values:
            return False
        if any(not v.startswith("!") for v in values) and mine not in values:
            return False
    return True


def package_name(path: str) -> str:
    """The package at a lock path: `node_modules/a/node_modules/@s/b` is `@s/b`."""
    return path.rsplit("node_modules/", 1)[-1]


def parse_npm_lock(raw: str, *, direct: Sequence[str]) -> tuple[PackagePin, ...]:
    """Pins of what the project installs, from a lockfileVersion 3 `package-lock.json`.

    Raises `PackError` on anything unsafe: a package that is not a registry
    tarball with a sha512 integrity, a link, an alias, or a bad path.
    """
    try:
        data = as_object(json.loads(raw))
    except json.JSONDecodeError as exc:
        raise PackError(f"the npm lock is not JSON: {exc}") from exc
    if data is None or data.get("lockfileVersion") != 3:
        raise PackError("the npm lock must be lockfileVersion 3")
    packages = as_object(data.get("packages"))
    if packages is None:
        raise PackError("the npm lock has no packages")
    wanted = {split_requirement(d)[0] for d in direct}
    pins: list[PackagePin] = []
    for path, value in packages.items():
        if path == "":
            continue
        entry = as_object(value)
        if entry is None or not _LOCK_PATH.fullmatch(path):
            raise PackError(f"the npm lock has an unusable entry: {path!r}")
        if entry.get("dev") is True:
            continue  # only the check tools need it; they come from the pack's own lock
        if entry.get("link") is True or entry.get("inBundle") is True:
            raise PackError(f"{path} is a link or a bundled copy; refused")
        name = package_name(path)
        if "name" in entry and entry.get("name") != name:
            raise PackError(f"{path} is an alias for {entry.get('name')!r}; refused")
        if entry.get("optional") is True and not _platform_ok(entry):
            continue  # built for another platform
        version = str(entry.get("version") or "")
        url = str(entry.get("resolved") or "")
        integrity = str(entry.get("integrity") or "")
        parsed = urlparse(url)
        if not _VERSION.fullmatch(version):
            raise PackError(f"{path} has an unusable version: {version!r}")
        if parsed.scheme != "https" or parsed.hostname != REGISTRY_HOST:
            raise PackError(f"{name} {version} would come from outside the registry: {url!r}")
        if not _INTEGRITY.fullmatch(integrity):
            raise PackError(f"{name} {version} has no sha512 integrity in the lock")
        top = path.count("node_modules/") == 1
        pins.append(
            PackagePin(
                name=name,
                version=version,
                sha256="",
                url=url,
                direct=top and name in wanted,
                integrity=integrity,
                path=path,
                install_script=entry.get("hasInstallScript") is True,
            )
        )
    missing = wanted - {p.name for p in pins if p.direct}
    if missing:
        raise PackError(f"the resolver did not resolve: {', '.join(sorted(missing))}")
    return tuple(sorted(pins, key=lambda p: p.path))


def lock_summary(pins: Sequence[PackagePin]) -> str:
    """The packages to install, one line each, for the user to read at a gate."""
    seen: dict[str, PackagePin] = {}
    for p in pins:
        seen.setdefault(f"{p.name}@{p.version}", p)
    lines = [
        f"{key}{' (asked for)' if p.direct else ''}"
        f"{' (has an install script, which ARK never runs)' if p.install_script else ''}"
        for key, p in sorted(seen.items())
    ]
    return "\n".join(lines) + "\n"


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _ok(sandbox: Sandbox, argv: tuple[str, ...], what: str, timeout_s: int = 300) -> None:
    res = sandbox.exec(Command(argv=argv, timeout_s=timeout_s))
    if not isinstance(res, Exited) or res.code != 0:
        detail = (res.stdout + res.stderr)[-1500:] if isinstance(res, Exited) else str(res)
        raise PackError(f"{what} failed: {detail}")


def npm_command(pack: StackPack) -> tuple[str, ...]:
    """Node and npm from the pack's locked tools wheel, with no user or project config."""
    bin_dir = pack.npm_node_bin
    return (
        "env",
        "NODE_OPTIONS=",
        f"HOME={RESOLVE_DIR}/home",
        f"npm_config_cache={RESOLVE_DIR}/cache",
        f"npm_config_userconfig={RESOLVE_DIR}/home/.npmrc",
        f"npm_config_globalconfig={RESOLVE_DIR}/home/.npmrc-global",
        f"{bin_dir}/node",
        f"{bin_dir.rsplit('/', 1)[0]}/lib/node_modules/npm/bin/npm-cli.js",
    )


def resolve_npm_in_sandbox(
    pack: StackPack,
    provider: SandboxProvider,
    run_id: RunId,
    requirements: Sequence[str],
    *,
    manifest: bytes,
    tool_wheels: Sequence[Path],
) -> Resolution:
    """Resolve `requirements` (`name@range`) against `manifest` in a registry-only window."""
    if not pack.registry_domains or pack.npm_node_bin == "":
        return Resolution((), "this pack cannot install npm packages")
    refused = check_requirements(requirements)
    if refused:
        return Resolution((), refused)
    try:
        wanted = manifest_with(manifest, requirements)
    except (PackError, ValueError) as exc:
        return Resolution((), f"package.json could not be read: {exc}")
    sandbox = provider.create(
        SandboxSpec(image_digest=pack.image_digest, run_id=run_id, label="resolve", cpus=2)
    )
    try:
        sandbox.set_network(Offline())
        try:
            deliver_tools(pack, tuple(tool_wheels), sandbox)
            _ok(sandbox, pack.commands["install"], "installing Node in the resolve sandbox")
            sandbox.put(_tar({".ark-resolve.tmp/package.json": wanted}))
            _ok(
                sandbox,
                (
                    "sh",
                    "-c",
                    f'rm -rf "{RESOLVE_DIR}" && mv /workspace/.ark-resolve.tmp "{RESOLVE_DIR}" '
                    f'&& mkdir -p "{RESOLVE_DIR}/home" && touch "{RESOLVE_DIR}/home/.npmrc" '
                    f'"{RESOLVE_DIR}/home/.npmrc-global"',
                ),
                "staging package.json",
            )
        except PackError as exc:
            return Resolution((), str(exc))
        argv = (
            *npm_command(pack),
            "install",
            "--package-lock-only",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--no-update-notifier",
            "--registry=https://registry.npmjs.org/",
            f"--prefix={RESOLVE_DIR}",
        )
        sandbox.set_network(AllowDomains(frozenset(pack.registry_domains)))
        try:
            res = sandbox.exec(Command(argv=argv, timeout_s=RESOLVE_TIMEOUT_S))
        finally:
            sandbox.set_network(Offline())
        if not isinstance(res, Exited):
            return Resolution((), f"the resolver did not finish: {res}")
        if res.code != 0:
            return Resolution((), "the resolver failed", (res.stdout + res.stderr)[-3000:])
        lock = sandbox.exec(
            Command(
                argv=("cat", f"{RESOLVE_DIR}/{NPM_LOCK}"),
                timeout_s=30,
                output_cap_bytes=LOCK_CAP_BYTES,
            )
        )
        if not isinstance(lock, Exited) or lock.code != 0:
            return Resolution((), f"the resolver wrote no lock: {lock}")
        if lock.truncated:
            return Resolution((), f"the resolver's lock is larger than {LOCK_CAP_BYTES} bytes")
        try:
            pins = parse_npm_lock(lock.stdout, direct=requirements)
        except PackError as exc:
            return Resolution((), str(exc))
        return Resolution(pins, lock=lock.stdout)
    finally:
        sandbox.destroy()


def _tool_of(pin: PackagePin) -> NpmTool:
    return NpmTool(pin.name, pin.version, pin.url, pin.integrity)


def fetch_npm_packages(
    lock: bytes, cache_dir: Path, *, url_opener: UrlOpener = default_urlopen
) -> tuple[Path, ...]:
    """The install set for a committed lock: a listing file, then the checked tarballs.

    The listing (`[[path under node_modules, tarball file name], ...]`) comes
    first so `install_npm_packages` unpacks each package where the lock puts it.
    """
    pins = parse_npm_lock(lock.decode("utf-8"), direct=())
    if not pins:
        return ()
    fetched = dict(
        fetch_tarballs(
            list({_tool_of(p): None for p in pins}),
            cache_dir / "packages",
            url_opener=url_opener,
        )
    )
    listing = [(p.path.removeprefix("node_modules/"), fetched[_tool_of(p)].name) for p in pins]
    body = json.dumps(listing).encode("utf-8")
    manifests = cache_dir / "installs"
    manifests.mkdir(parents=True, exist_ok=True)
    path = manifests / f"{hashlib.sha256(body).hexdigest()[:24]}.json"
    path.write_bytes(body)
    return (path, *dict.fromkeys(fetched[_tool_of(p)] for p in pins))


def install_npm_packages(files: Sequence[Path], sandbox: Sandbox) -> None:
    """Unpack the install set into `/workspace/node_modules`, replacing whatever was there."""
    if not files:
        return
    listing_file, *tarballs = files
    if listing_file.suffix != ".json":
        raise PackError("the npm install set must start with its listing")
    raw = json.loads(listing_file.read_text(encoding="utf-8"))
    listing = [(str(a), str(b)) for a, b in raw]
    names = {t.name for t in tarballs}
    for path, file in listing:
        if not _LOCK_PATH.fullmatch(f"node_modules/{path}") or file not in names:
            raise PackError(f"the npm install listing is not usable: {path!r}")
    unpack_tarballs(listing, tarballs, sandbox, "/workspace", clear="/workspace/node_modules")


__all__ = [
    "MANIFEST",
    "NPM_LOCK",
    "check_requirements",
    "fetch_npm_packages",
    "install_npm_packages",
    "is_npm_lock",
    "lock_named",
    "lock_summary",
    "manifest_with",
    "npm_command",
    "package_name",
    "parse_npm_lock",
    "requirement_line",
    "resolve_npm_in_sandbox",
    "split_requirement",
]
