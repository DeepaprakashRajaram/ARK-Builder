"""The built project's own third-party packages (B1; ADR-026, SEC-15, ARCHITECTURE §5).

- `resolve_in_sandbox`: a fresh sandbox resolves the plan's packages with the
  pack's `resolve` command (pip's dry run with a JSON report) while its network
  reaches only the pack's registry domains. Wheels only (`--only-binary`), so no
  package code runs. The network is closed again before anything else runs.
- `parse_pip_report`: exact pins (name, version, wheel URL, sha256) from that
  report; anything that is not a wheel from a registry domain is refused.
- `lock_text`: the lock ARK commits (`name==version --hash=sha256:...`), in the
  same format as the pack's tools lock, so `fetch_wheelhouse` downloads and
  checks the wheels on the host.
- `install_project_packages`: delivers the locked wheels to a sandbox and runs
  the pack's offline `install` command (`--no-index --require-hashes`).
"""

from __future__ import annotations

import io
import json
import re
import tarfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

from ark.domain.ids import RunId
from ark.domain.ports import Sandbox, SandboxProvider
from ark.domain.values import AllowDomains, Command, Exited, Offline, SandboxSpec

from .pack import PackError, StackPack

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+!_-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
RESOLVE_TIMEOUT_S = 600
#: pip's JSON report lists every package with its metadata: far above the 8 KB default.
REPORT_CAP_BYTES = 4 * 1024 * 1024
INSTALL_TIMEOUT_S = 600


@dataclass(frozen=True)
class PackagePin:
    """One resolved wheel: what the lock pins and the host downloads."""

    name: str
    version: str
    sha256: str
    url: str
    direct: bool  # the plan asked for it; otherwise it came in as a dependency
    #: B4b, npm only: the sha512 integrity, the path in node_modules and whether
    #: the package has an install script (which ARK never runs).
    integrity: str = ""
    path: str = ""
    install_script: bool = False


@dataclass(frozen=True)
class Resolution:
    pins: tuple[PackagePin, ...]
    error: str = ""  # why there is no usable resolution ("" when there is)
    output: str = ""
    #: B4b: the lock the resolver wrote itself (npm's package-lock.json); "" for pip,
    #: whose lock ARK writes from the pins with `lock_text`.
    lock: str = ""

    def lock_text(self) -> str:
        """The lock to commit."""
        return self.lock or lock_text(self.pins)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_pip_report(
    raw: str, *, registry_domains: Sequence[str], direct: Sequence[str]
) -> tuple[PackagePin, ...]:
    """Pins from `pip install --dry-run --report` JSON. Raises `PackError` on anything unsafe."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PackError(f"the resolver's report is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PackError("the resolver's report is not a JSON object")
    items = cast("dict[str, object]", data).get("install")
    if not isinstance(items, list):
        raise PackError("the resolver's report has no install list")
    wanted = {_norm(d) for d in direct}
    hosts = {h.lower() for h in registry_domains}
    pins: list[PackagePin] = []
    for item in cast("list[object]", items):
        entry = cast("dict[str, object]", item) if isinstance(item, dict) else {}
        meta = cast("dict[str, object]", entry.get("metadata") or {})
        info = cast("dict[str, object]", entry.get("download_info") or {})
        archive = cast("dict[str, object]", info.get("archive_info") or {})
        hashes = cast("dict[str, object]", archive.get("hashes") or {})
        name = str(meta.get("name") or "")
        version = str(meta.get("version") or "")
        url = str(info.get("url") or "")
        digest = str(hashes.get("sha256") or "").lower()
        if not digest and str(archive.get("hash") or "").startswith("sha256="):
            digest = str(archive.get("hash"))[len("sha256=") :].lower()
        parsed = urlparse(url)
        if not _NAME.fullmatch(name) or not _VERSION.fullmatch(version):
            raise PackError(f"the resolver named an unusable package: {name!r} {version!r}")
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in hosts:
            raise PackError(f"{name} {version} would come from outside the registry: {url!r}")
        if not parsed.path.endswith(".whl"):
            raise PackError(f"{name} {version} has no wheel; source builds are refused")
        if not _SHA256.fullmatch(digest):
            raise PackError(f"{name} {version} has no sha256 in the resolver's report")
        pins.append(PackagePin(name, version, digest, url, _norm(name) in wanted))
    missing = wanted - {_norm(p.name) for p in pins}
    if missing:
        raise PackError(f"the resolver did not resolve: {', '.join(sorted(missing))}")
    return tuple(sorted(pins, key=lambda p: _norm(p.name)))


def lock_text(pins: Sequence[PackagePin]) -> str:
    """The committed lock, one hash-pinned wheel per line (the tools-lock format)."""
    lines = [
        "# The project's third-party packages, resolved, vetted and locked by ARK (B1).",
        "# Installed offline with --require-hashes. Do not edit; a change needs approval.",
    ]
    lines += [f"{p.name}=={p.version} --hash=sha256:{p.sha256}" for p in pins]
    return "\n".join(lines) + "\n"


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _move(sandbox: Sandbox, staged: str, target: str) -> None:
    res = sandbox.exec(
        Command(
            argv=("sh", "-c", f'rm -rf "{target}" && mv "/workspace/{staged}" "{target}"'),
            timeout_s=60,
        )
    )
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"could not move {staged} to {target}: {res}")


def untyped_libraries(wheels: Sequence[Path]) -> list[str]:
    """The top-level modules in these wheels that carry no types (B11).

    A module is typed when its wheel ships `py.typed` in it, or any wheel is its
    stub package (`<module>-stubs/`). The rest (scikit-learn, say) go in
    basedpyright's `allowedUntypedLibraries`, so strict checking accepts their
    untyped members, while what they return is still given a type in the code.
    """
    tops: set[str] = set()
    typed: set[str] = set()
    for wheel in wheels:
        if not wheel.name.endswith(".whl"):
            continue
        with zipfile.ZipFile(wheel) as zf:
            names = zf.namelist()
        for name in names:
            top, _, rest = name.partition("/")
            if top.endswith((".dist-info", ".data")) or not top:
                continue
            if top.endswith("-stubs"):
                typed.add(top.removesuffix("-stubs"))
            elif rest == "py.typed":
                typed.add(top)
            elif rest == "__init__.py" or (not rest and top.endswith(".py")):
                tops.add(top.removesuffix(".py"))
    return sorted(t for t in tops - typed if not t.startswith("_"))


#: B11: GPU runtimes that some packages (PyTorch's PyPI wheels) pull in.
_GPU_PACKAGE = re.compile(r"^(?:nvidia-[a-z0-9-]+|triton|cuda-[a-z0-9-]+|cupy(?:-[a-z0-9-]+)?)$")


def gpu_packages(pins: Sequence[PackagePin]) -> list[str]:
    """The pins that are GPU libraries (B11: machine learning at CPU scale)."""
    return sorted(p.name for p in pins if _GPU_PACKAGE.match(p.name.lower()))


def resolve_in_sandbox(
    pack: StackPack,
    provider: SandboxProvider,
    run_id: RunId,
    requirements: Sequence[str],
) -> Resolution:
    """Resolve `requirements` (pip requirement lines) in an install-only network window."""
    if not pack.packages_resolve or not pack.registry_domains:
        return Resolution((), "this pack cannot install project packages")
    for line in requirements:
        if not line or any(c in line for c in "\n\r;@") or line.startswith("-"):
            return Resolution((), f"refused requirement {line!r}: name and version only")
    direct = [re.split(r"[<>=!~ \[]", r, maxsplit=1)[0] for r in requirements]
    sandbox = provider.create(
        SandboxSpec(image_digest=pack.image_digest, run_id=run_id, label="resolve", cpus=2)
    )
    try:
        sandbox.set_network(Offline())
        staged = ".ark-requirements.tmp"
        sandbox.put(_tar({staged: ("\n".join(requirements) + "\n").encode("utf-8")}))
        _move(sandbox, staged, pack.packages_guest_requirements)
        sandbox.set_network(AllowDomains(frozenset(pack.registry_domains)))
        try:
            res = sandbox.exec(Command(argv=pack.packages_resolve, timeout_s=RESOLVE_TIMEOUT_S))
        finally:
            sandbox.set_network(Offline())
        if not isinstance(res, Exited):
            return Resolution((), f"the resolver did not finish: {res}")
        if res.code != 0:
            return Resolution((), "the resolver failed", (res.stdout + res.stderr)[-3000:])
        report = sandbox.exec(
            Command(
                argv=("cat", pack.packages_guest_report),
                timeout_s=30,
                output_cap_bytes=REPORT_CAP_BYTES,
            )
        )
        if not isinstance(report, Exited) or report.code != 0:
            return Resolution((), f"the resolver wrote no report: {report}")
        if report.truncated:
            return Resolution((), f"the resolver's report is larger than {REPORT_CAP_BYTES} bytes")
        try:
            pins = parse_pip_report(
                report.stdout, registry_domains=pack.registry_domains, direct=direct
            )
        except PackError as exc:
            return Resolution((), str(exc))
        gpu = gpu_packages(pins)
        if gpu:
            return Resolution(
                (),
                "these packages are GPU libraries, which ARK's CPU sandbox cannot use and "
                f"which weigh several GB: {', '.join(gpu)}. Choose CPU-only packages "
                "(scikit-learn, NumPy)",
            )
        return Resolution(pins)
    finally:
        sandbox.destroy()


def install_project_packages(pack: StackPack, wheels: Sequence[Path], sandbox: Sandbox) -> None:
    """Deliver the locked wheels and install them offline; raises `PackError` on failure."""
    if not wheels:
        return
    if pack.packages_format == "npm":
        from .npm_packages import install_npm_packages

        install_npm_packages(wheels, sandbox)
        return
    if not pack.packages_install:
        raise PackError("this pack cannot install project packages")
    staged = ".ark-pkgs-staging.tmp"
    sandbox.put(_tar({f"{staged}/{w.name}": w.read_bytes() for w in wheels}))
    _move(sandbox, staged, pack.packages_guest_wheels_dir)
    res = sandbox.exec(Command(argv=pack.packages_install, timeout_s=INSTALL_TIMEOUT_S))
    if not isinstance(res, Exited) or res.code != 0:
        detail = (res.stdout + res.stderr)[-2000:] if isinstance(res, Exited) else str(res)
        raise PackError(f"installing the project's packages offline failed: {detail}")


__all__ = [
    "PackagePin",
    "Resolution",
    "gpu_packages",
    "install_project_packages",
    "lock_text",
    "parse_pip_report",
    "resolve_in_sandbox",
    "untyped_libraries",
]
