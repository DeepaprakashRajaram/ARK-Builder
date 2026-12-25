"""Project packages (B1): resolve in an install-only window, lock, install offline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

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
from ark.verify import load_pack
from ark.verify.pack import PackError
from ark.verify.project_packages import (
    PackagePin,
    install_project_packages,
    lock_text,
    parse_pip_report,
    resolve_in_sandbox,
)
from ark.verify.wheelhouse import parse_tools_lockfile

PACK = load_pack(Path(__file__).resolve().parents[1] / "packs" / "python")
DOMAINS = ("pypi.org", "files.pythonhosted.org")
SHA_A = "a" * 64
SHA_B = "b" * 64


def item(name: str, version: str, sha: str, url: str | None = None) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "version": version},
        "download_info": {
            "url": url
            or f"https://files.pythonhosted.org/packages/x/{name}-{version}-py3-none-any.whl",
            "archive_info": {"hashes": {"sha256": sha}},
        },
    }


def report(*items: dict[str, Any]) -> str:
    return json.dumps({"version": "1", "install": list(items)})


def test_a_report_gives_exact_pins_marking_direct_and_transitive() -> None:
    pins = parse_pip_report(
        report(item("Requests", "2.32.3", SHA_A), item("idna", "3.10", SHA_B)),
        registry_domains=DOMAINS,
        direct=["requests"],
    )
    assert [(p.name, p.version, p.direct) for p in pins] == [
        ("idna", "3.10", False),
        ("Requests", "2.32.3", True),
    ]


@pytest.mark.parametrize(
    ("entry", "fragment"),
    [
        (
            item("evil", "1.0", SHA_A, "https://evil.example/evil-1.0-py3-none-any.whl"),
            "outside the registry",
        ),
        (
            item("plain", "1.0", SHA_A, "http://files.pythonhosted.org/plain-1.0-py3-none-any.whl"),
            "outside the registry",
        ),
        (
            item("src", "1.0", SHA_A, "https://files.pythonhosted.org/src-1.0.tar.gz"),
            "source builds are refused",
        ),
        (item("nohash", "1.0", ""), "no sha256"),
        (item("bad name", "1.0", SHA_A), "unusable package"),
    ],
)
def test_unsafe_report_entries_are_refused(entry: dict[str, Any], fragment: str) -> None:
    with pytest.raises(PackError, match=fragment):
        parse_pip_report(report(entry), registry_domains=DOMAINS, direct=[])


def test_a_direct_package_missing_from_the_report_is_refused() -> None:
    with pytest.raises(PackError, match="did not resolve: rich"):
        parse_pip_report(
            report(item("idna", "3.10", SHA_B)), registry_domains=DOMAINS, direct=["rich"]
        )


def test_the_lock_uses_the_tools_lock_format(tmp_path: Path) -> None:
    pins = (
        PackagePin("idna", "3.10", SHA_B, "u", False),
        PackagePin("requests", "2.32.3", SHA_A, "u", True),
    )
    path = tmp_path / "requirements.lock"
    path.write_text(lock_text(pins), encoding="utf-8")
    parsed = parse_tools_lockfile(path)
    assert [(p.name, p.version, p.sha256) for p in parsed] == [
        ("idna", "3.10", SHA_B),
        ("requests", "2.32.3", SHA_A),
    ]


class Box:
    def __init__(self, resolve_result: ExecResult, report_text: str) -> None:
        self.policies: list[NetworkPolicy] = []
        self.commands: list[tuple[tuple[str, ...], str]] = []
        self.puts: list[bytes] = []
        self.resolve_result = resolve_result
        self.report_text = report_text
        self.destroyed = False

    def put(self, archive: bytes) -> None:
        self.puts.append(archive)

    def exec(self, cmd: Command) -> ExecResult:
        policy = type(self.policies[-1]).__name__ if self.policies else "none"
        self.commands.append((cmd.argv, policy))
        if cmd.argv == PACK.packages_resolve:
            return self.resolve_result
        if cmd.argv[:1] == ("cat",):
            return Exited(0, self.report_text, "")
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


def test_resolving_opens_the_registry_only_for_the_resolver_and_closes_it() -> None:
    box = Box(Exited(0, "", ""), report(item("requests", "2.32.3", SHA_A)))
    out = resolve_in_sandbox(PACK, Provider(box), RunId("r"), ["requests>=2.32,<3"])
    assert out.error == "" and [p.name for p in out.pins] == ["requests"]
    allowed = [p for p in box.policies if isinstance(p, AllowDomains)]
    assert len(allowed) == 1 and set(allowed[0].domains) == set(DOMAINS)
    assert isinstance(box.policies[-1], Offline)
    ran = {argv: policy for argv, policy in box.commands}
    assert ran[PACK.packages_resolve] == "AllowDomains"
    assert all(
        policy == "Offline" for argv, policy in box.commands if argv != PACK.packages_resolve
    )
    assert box.destroyed


def test_a_failed_resolution_says_so_and_destroys_the_sandbox() -> None:
    box = Box(Exited(1, "", "ERROR: No matching distribution found for nosuchpkg"), "")
    out = resolve_in_sandbox(PACK, Provider(box), RunId("r"), ["nosuchpkg==1.0"])
    assert out.error == "the resolver failed" and "nosuchpkg" in out.output
    assert box.destroyed and isinstance(box.policies[-1], Offline)


@pytest.mark.parametrize("line", ["-e .", "pkg @ https://x/y.whl", "pkg; os_name == 'nt'", "a\nb"])
def test_requirement_lines_other_than_name_and_version_are_refused(line: str) -> None:
    box = Box(Exited(0, "", ""), "")
    out = resolve_in_sandbox(PACK, Provider(box), RunId("r"), [line])
    assert out.error.startswith("refused requirement")
    assert box.commands == []


def test_installing_delivers_the_wheels_and_runs_the_offline_install(tmp_path: Path) -> None:
    wheel = tmp_path / "requests-2.32.3-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    box = Box(Exited(0, "", ""), "")
    install_project_packages(PACK, [wheel], box)
    assert box.commands[-1][0] == PACK.packages_install
    assert "--no-index" in PACK.packages_install and "--require-hashes" in PACK.packages_install


def test_no_wheels_means_nothing_to_install() -> None:
    box = Box(Exited(0, "", ""), "")
    install_project_packages(PACK, [], box)
    assert box.commands == [] and box.puts == []


def test_a_truncated_report_is_refused_not_parsed() -> None:
    class Cut(Box):
        def exec(self, cmd: Command) -> ExecResult:
            if cmd.argv[:1] == ("cat",):
                assert cmd.output_cap_bytes >= 1024 * 1024
                return Exited(0, '{"install": [', "", truncated=True)
            return super().exec(cmd)

    box = Cut(Exited(0, "", ""), "")
    out = resolve_in_sandbox(PACK, Provider(box), RunId("r"), ["tabulate"])
    assert out.error.startswith("the resolver's report is larger than")


def test_gpu_libraries_are_refused_at_resolution() -> None:
    # B11: PyTorch's PyPI wheels pull in several GB of GPU runtimes the sandbox cannot use.
    box = Box(
        Exited(0, "", ""),
        report(item("torch", "2.9.0", SHA_A), item("nvidia-cublas-cu12", "12.8.1", SHA_B)),
    )
    out = resolve_in_sandbox(PACK, Provider(box), RunId("r"), ["torch"])
    assert out.pins == () and "nvidia-cublas-cu12" in out.error and "CPU" in out.error
    assert box.destroyed
