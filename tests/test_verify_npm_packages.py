"""The project's npm packages (B4b): resolve, lock, vet, fetch by integrity, unpack."""

from __future__ import annotations

import io
import json
import tarfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from ark.adapters.package_index import Fetch, NpmIndex
from ark.domain.ids import RunId
from ark.domain.values import (
    AllowDomains,
    Command,
    ExecResult,
    Exited,
    ExportLimits,
    HealthReport,
    NetworkPolicy,
    Offline,
    SandboxSpec,
    UntrustedArchive,
)
from ark.domain.vetting import FlagKind, PackageFacts, VettingRules, vet_packages
from ark.verify import load_pack
from ark.verify.npm_packages import (
    check_requirements,
    fetch_npm_packages,
    install_npm_packages,
    lock_named,
    lock_summary,
    manifest_with,
    parse_npm_lock,
    resolve_npm_in_sandbox,
    split_requirement,
)
from ark.verify.npm_tools import integrity_of
from ark.verify.pack import PackError

ROOT = Path(__file__).resolve().parents[1]
PACK = load_pack(ROOT / "packs" / "typescript")
TEMPLATE = (ROOT / "packs" / "typescript" / "template" / "package.json").read_bytes()


def tgz(name: str, body: str = "export const x = 1;\n") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path, text in (
            ("package/package.json", json.dumps({"name": name})),
            ("package/index.js", body),
        ):
            data = text.encode("utf-8")
            info = tarfile.TarInfo(path)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


TARBALLS = {n: tgz(n) for n in ("ms", "debug", "@scope/pkg", "typescript", "fsevents")}


def url(name: str, version: str) -> str:
    base = name.rsplit("/", 1)[-1]
    return f"https://registry.npmjs.org/{name}/-/{base}-{version}.tgz"


def entry(name: str, version: str, **extra: Any) -> dict[str, Any]:
    return {
        "version": version,
        "resolved": url(name, version),
        "integrity": integrity_of(TARBALLS.get(name, tgz(name))),
        **extra,
    }


def lock(**packages: dict[str, Any]) -> str:
    body: dict[str, Any] = {"": {"name": "ark-project", "version": "0.1.0"}}
    body.update(packages)
    return json.dumps(
        {"name": "ark-project", "lockfileVersion": 3, "requires": True, "packages": body}
    )


GOOD = lock(
    **{
        "node_modules/debug": entry("debug", "4.4.1", dependencies={"ms": "^2.1.3"}),
        "node_modules/ms": entry("ms", "2.1.3"),
        "node_modules/debug/node_modules/@scope/pkg": entry("@scope/pkg", "1.0.0"),
        "node_modules/typescript": entry("typescript", "7.1.2", dev=True),
        "node_modules/fsevents": entry(
            "fsevents", "2.3.3", optional=True, os=["darwin"], hasInstallScript=True
        ),
    }
)


# ------------------------------------------------------------------ the lock


def test_the_lock_pins_what_the_project_installs_and_marks_the_direct_ones() -> None:
    pins = parse_npm_lock(GOOD, direct=["debug@^4"])
    assert [(p.path, p.name, p.version, p.direct) for p in pins] == [
        ("node_modules/debug", "debug", "4.4.1", True),
        ("node_modules/debug/node_modules/@scope/pkg", "@scope/pkg", "1.0.0", False),
        ("node_modules/ms", "ms", "2.1.3", False),
    ]
    # The check tools (dev) come from the pack's own lock; fsevents is for macOS only.
    assert all(p.integrity.startswith("sha512-") for p in pins)


def test_a_platform_package_for_linux_x64_is_kept() -> None:
    raw = lock(
        **{
            "node_modules/a": entry("a", "1.0.0", optional=True, os=["linux"], cpu=["x64"]),
            "node_modules/b": entry("b", "1.0.0", optional=True, cpu=["!x64"]),
        }
    )
    assert [p.name for p in parse_npm_lock(raw, direct=())] == ["a"]


@pytest.mark.parametrize(
    ("packages", "fragment"),
    [
        (
            {"node_modules/x": {**entry("x", "1.0.0"), "resolved": "https://evil.example/x.tgz"}},
            "outside the registry",
        ),
        (
            {"node_modules/x": {**entry("x", "1.0.0"), "resolved": url("x", "1.0.0")[:4] + ""}},
            "outside the registry",
        ),
        ({"node_modules/x": {**entry("x", "1.0.0"), "integrity": "sha1-abc"}}, "integrity"),
        ({"node_modules/x": {**entry("x", "1.0.0"), "name": "y"}}, "alias"),
        ({"node_modules/x": {"resolved": "../x", "link": True}}, "link"),
        ({"node_modules/../x": entry("x", "1.0.0")}, "unusable entry"),
        ({"src/x": entry("x", "1.0.0")}, "unusable entry"),
        ({"node_modules/x": {**entry("x", "1.0.0"), "version": "latest"}}, "version"),
    ],
)
def test_unsafe_lock_entries_are_refused(packages: dict[str, Any], fragment: str) -> None:
    with pytest.raises(PackError, match=fragment):
        parse_npm_lock(lock(**packages), direct=())


def test_a_direct_package_missing_from_the_lock_is_refused() -> None:
    with pytest.raises(PackError, match="did not resolve: left-pad"):
        parse_npm_lock(GOOD, direct=["debug", "left-pad@1"])


def test_a_direct_name_only_nested_does_not_count_as_resolved() -> None:
    raw = lock(**{"node_modules/a/node_modules/ms": entry("ms", "2.1.3")})
    with pytest.raises(PackError, match="did not resolve: ms"):
        parse_npm_lock(raw, direct=["ms"])


def test_only_lockfile_version_3_is_read() -> None:
    with pytest.raises(PackError, match="lockfileVersion 3"):
        parse_npm_lock(json.dumps({"lockfileVersion": 2, "packages": {}}), direct=())


# ------------------------------------------------------------------ requests and manifest


@pytest.mark.parametrize(
    "line",
    [
        "x@https://evil.example/x.tgz",
        "x@git+ssh://github.com/a/b",
        "x@file:../x",
        "x@npm:other@1",
        "x@github:a/b",
        "UPPER@1.0.0",
        "../x",
        "x@latest\n",
    ],
)
def test_requirements_other_than_a_name_and_a_range_are_refused(line: str) -> None:
    assert check_requirements([line]).startswith("refused package")


@pytest.mark.parametrize("line", ["ms", "ms@^2.1.3", "@scope/pkg@>=1 <2", "a@1.x || 2.x"])
def test_names_and_semver_ranges_are_accepted(line: str) -> None:
    assert check_requirements([line]) == ""


def test_a_scoped_name_keeps_its_at_sign() -> None:
    assert split_requirement("@scope/pkg@^1") == ("@scope/pkg", "^1")
    assert split_requirement("@scope/pkg") == ("@scope/pkg", "*")


def test_the_manifest_declares_exactly_the_requested_ranges_and_keeps_the_rest() -> None:
    out = json.loads(manifest_with(TEMPLATE, ["ms@^2.1.3", "debug@^4"]))
    assert out["dependencies"] == {"debug": "^4", "ms": "^2.1.3"}
    assert out["devDependencies"] == json.loads(TEMPLATE)["devDependencies"]
    again = json.loads(manifest_with(json.dumps(out).encode(), ["ms@^2.1.3"]))
    assert again["dependencies"] == {"ms": "^2.1.3"}


def test_the_lock_takes_the_project_name() -> None:
    renamed = json.loads(lock_named(GOOD, "tally"))
    assert renamed["name"] == "tally" and renamed["packages"][""]["name"] == "tally"


def test_the_lock_root_declares_the_same_ranges_as_package_json() -> None:
    # Resolved as `ms` (any version), declared as `ms@^2.1.3`: npm ci needs both alike.
    root = json.loads(lock_named(GOOD, "durs", ["ms@^2.1.3"]))["packages"][""]
    assert root["dependencies"] == {"ms": "^2.1.3"} and root["name"] == "durs"


def test_the_gate_summary_lists_each_package_once() -> None:
    pins = parse_npm_lock(GOOD, direct=["debug"])
    text = lock_summary(pins)
    assert "debug@4.4.1 (asked for)" in text and "ms@2.1.3" in text
    assert "typescript" not in text


# ------------------------------------------------------------------ fetch and install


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


def opener(seen: list[str], corrupt: str = "") -> Callable[[Any, float], Resp]:
    def open_(req: Any, timeout_s: float) -> Resp:
        del timeout_s
        seen.append(req.full_url)
        name = next(n for n in TARBALLS if req.full_url.startswith(url(n, "")[: -len("-.tgz")]))
        return Resp(b"tampered" if name == corrupt else TARBALLS[name])

    return open_


def test_the_install_set_is_a_listing_then_each_checked_tarball(tmp_path: Path) -> None:
    seen: list[str] = []
    files = fetch_npm_packages(GOOD.encode(), tmp_path, url_opener=opener(seen))
    listing = json.loads(files[0].read_text(encoding="utf-8"))
    assert [path for path, _ in listing] == ["debug", "debug/node_modules/@scope/pkg", "ms"]
    assert {f.name for f in files[1:]} == {name for _, name in listing}
    assert not any("typescript" in u or "fsevents" in u for u in seen)
    again: list[str] = []
    fetch_npm_packages(GOOD.encode(), tmp_path, url_opener=opener(again))
    assert again == []  # cached, and checked again


def test_a_tarball_that_does_not_match_its_integrity_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PackError, match="does not match its integrity"):
        fetch_npm_packages(GOOD.encode(), tmp_path, url_opener=opener([], corrupt="ms"))


def test_a_cached_tarball_changed_on_disk_is_refused(tmp_path: Path) -> None:
    files = fetch_npm_packages(GOOD.encode(), tmp_path, url_opener=opener([]))
    files[-1].write_bytes(b"changed")
    with pytest.raises(PackError, match="does not match"):
        fetch_npm_packages(GOOD.encode(), tmp_path, url_opener=opener([]))


class Box:
    def __init__(self, lock_text: str = GOOD, resolve: ExecResult | None = None) -> None:
        self.policies: list[NetworkPolicy] = []
        self.commands: list[tuple[tuple[str, ...], str]] = []
        self.puts: list[bytes] = []
        self.lock_text = lock_text
        self.resolve = resolve or Exited(0, "", "")
        self.destroyed = False

    def put(self, archive: bytes) -> None:
        self.puts.append(archive)

    def exec(self, cmd: Command) -> ExecResult:
        policy = type(self.policies[-1]).__name__ if self.policies else "none"
        self.commands.append((cmd.argv, policy))
        if "--package-lock-only" in cmd.argv:
            return self.resolve
        if cmd.argv[:1] == ("cat",):
            return Exited(0, self.lock_text, "")
        return Exited(0, "", "")

    def get(self, include: object, limits: ExportLimits) -> UntrustedArchive:
        del include, limits
        return UntrustedArchive(b"")

    def set_network(self, policy: NetworkPolicy) -> None:
        self.policies.append(policy)

    def destroy(self) -> None:
        self.destroyed = True


class Provider:
    def __init__(self, box: Box) -> None:
        self.box = box

    def self_test(self) -> HealthReport:
        return HealthReport(())

    def create(self, spec: SandboxSpec) -> Box:
        del spec
        return self.box

    def reap(self, run_id: RunId) -> list[str]:
        del run_id
        return []


def test_installing_unpacks_into_workspace_node_modules_offline(tmp_path: Path) -> None:
    files = fetch_npm_packages(GOOD.encode(), tmp_path, url_opener=opener([]))
    box = Box()
    install_npm_packages(files, box)
    assert len(box.commands) == 1
    script = box.commands[0][0][-1]
    assert 'rm -rf "/workspace/node_modules"' in script
    assert '"/workspace"' in script and "unpack.py" in script
    assert "npm-cli" not in script  # npm's own install never runs


def test_an_install_listing_that_names_an_unknown_tarball_is_refused(tmp_path: Path) -> None:
    listing = tmp_path / "x.json"
    listing.write_text(json.dumps([["../../etc", "a.tgz"]]), encoding="utf-8")
    tarball = tmp_path / "a.tgz"
    tarball.write_bytes(b"")
    with pytest.raises(PackError, match="not usable"):
        install_npm_packages([listing, tarball], Box())


def test_resolving_opens_only_the_registry_and_only_for_npm(tmp_path: Path) -> None:
    wheel = tmp_path / "node.whl"
    wheel.write_bytes(b"w")
    box = Box()
    out = resolve_npm_in_sandbox(
        PACK, Provider(box), RunId("r"), ["debug@^4"], manifest=TEMPLATE, tool_wheels=[wheel]
    )
    assert out.error == "" and out.lock == GOOD
    assert [p.name for p in out.pins if p.direct] == ["debug"]
    allowed = [p for p in box.policies if isinstance(p, AllowDomains)]
    assert len(allowed) == 1 and set(allowed[0].domains) == {"registry.npmjs.org"}
    assert isinstance(box.policies[-1], Offline) and box.destroyed
    for argv, policy in box.commands:
        assert (policy == "AllowDomains") == ("--package-lock-only" in argv)
    npm = next(argv for argv, _ in box.commands if "--package-lock-only" in argv)
    assert "--ignore-scripts" in npm and "NODE_OPTIONS=" in npm
    staged = None
    for archive in box.puts:
        tf = tarfile.open(fileobj=io.BytesIO(archive))
        if ".ark-resolve.tmp/package.json" in tf.getnames():
            staged = tf.extractfile(".ark-resolve.tmp/package.json")
    assert staged is not None
    assert json.loads(staged.read())["dependencies"] == {"debug": "^4"}


def test_a_refused_request_never_creates_a_sandbox(tmp_path: Path) -> None:
    box = Box()
    out = resolve_npm_in_sandbox(
        PACK, Provider(box), RunId("r"), ["x@git+https://a/b"], manifest=TEMPLATE, tool_wheels=[]
    )
    assert out.error.startswith("refused package") and box.commands == []


def test_a_failed_npm_resolution_says_so_and_closes_the_network() -> None:
    box = Box(resolve=Exited(1, "", "npm error 404 Not Found - nosuchpkg"))
    out = resolve_npm_in_sandbox(
        PACK, Provider(box), RunId("r"), ["nosuchpkg"], manifest=TEMPLATE, tool_wheels=[]
    )
    assert out.error == "the resolver failed" and "nosuchpkg" in out.output
    assert isinstance(box.policies[-1], Offline) and box.destroyed


def test_a_resolved_lock_with_an_outside_package_is_refused() -> None:
    bad = lock(**{"node_modules/debug": {**entry("debug", "4.4.1"), "resolved": "https://x.io/d"}})
    out = resolve_npm_in_sandbox(
        PACK, Provider(Box(bad)), RunId("r"), ["debug"], manifest=TEMPLATE, tool_wheels=[]
    )
    assert "outside the registry" in out.error and out.pins == ()


# ------------------------------------------------------------------ vetting


def doc(**versions: dict[str, Any]) -> bytes:
    return json.dumps(
        {
            "dist-tags": {"latest": "2.0.0"},
            "license": "MIT",
            "time": {
                "created": "2015-01-01T00:00:00Z",
                "1.0.0": "2020-01-01T00:00:00Z",
                "2.0.0": "2026-06-01T00:00:00Z",
                "modified": "2026-12-01T00:00:00Z",
            },
            "versions": versions,
        }
    ).encode()


def fake_fetch(body: bytes, vulns: list[str], calls: list[Any]) -> Fetch:
    def fetch(address: str, data: bytes | None) -> tuple[int, bytes]:
        calls.append((address, json.loads(data) if data else None))
        if address.startswith("https://api.osv.dev/"):
            return 200, json.dumps({"vulns": [{"id": v} for v in vulns]}).encode()
        return 200, body

    return fetch


def test_npm_facts_describe_the_resolved_version() -> None:
    calls: list[Any] = []
    body = doc(
        **{
            "1.0.0": {"deprecated": "use 2", "scripts": {"postinstall": "node x.js"}},
            "2.0.0": {"scripts": {"test": "x"}},
        }
    )
    old = NpmIndex(fake_fetch(body, ["GHSA-1"], calls)).facts("@scope/pkg@1.0.0")
    assert (old.found, old.version, old.latest) == (True, "1.0.0", "2.0.0")
    assert old.deprecated == "use 2" and old.install_script and old.vulns == ("GHSA-1",)
    assert old.last_release == date(2026, 6, 1) and old.licence == "MIT"
    assert calls[0][0] == "https://registry.npmjs.org/@scope%2Fpkg"
    assert calls[1][1] == {
        "package": {"name": "@scope/pkg", "ecosystem": "npm"},
        "version": "1.0.0",
    }
    latest = NpmIndex(fake_fetch(body, [], [])).facts("@scope/pkg")
    assert latest.version == "2.0.0" and not latest.deprecated and not latest.install_script


def test_an_unknown_npm_name_or_version_is_not_found() -> None:
    gone = NpmIndex(lambda a, d: (404, b"")).facts("nosuchpkg")
    assert not gone.found and not gone.error
    empty: dict[str, Any] = {}
    body = doc(**{"2.0.0": empty})
    missing = NpmIndex(fake_fetch(body, [], [])).facts("x@9.9.9")
    assert not missing.found and "no version" in missing.error
    assert not NpmIndex(fake_fetch(body, [], [])).facts("Bad Name").found


def test_npm_vetting_flags_deprecated_and_install_script_packages() -> None:
    rules = VettingRules(target_python=None, registry="npm")
    facts = {
        "a": PackageFacts("a", True, latest="1.0.0", version="1.0.0", deprecated="old"),
        "b": PackageFacts("b", True, latest="1.0.0", version="1.0.0", install_script=True),
        "c": PackageFacts("c", False),
    }
    flags = vet_packages(["a", "b", "c"], facts, rules, today=date(2026, 12, 24), accepted={})
    kinds = {(f.subject, f.kind) for f in flags}
    assert kinds == {
        ("a", FlagKind.DEPRECATED),
        ("b", FlagKind.INSTALL_SCRIPT),
        ("c", FlagKind.UNKNOWN),
    }
    assert all(f.blocks for f in flags)
    assert "npm has no package" in next(f.detail for f in flags if f.subject == "c")
    accepted = vet_packages(
        ["a"], facts, rules, today=date(2026, 12, 24), accepted={"a": "only option"}
    )
    assert not accepted[0].blocks
