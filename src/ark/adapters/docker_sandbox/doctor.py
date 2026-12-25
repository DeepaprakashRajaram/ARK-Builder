"""Health checks for Docker Sandboxes (`sbx`) and host resources (S1.4)."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from ark.domain.values import CheckOutcome, HealthReport

REQUIRED_SETTINGS: dict[str, object] = {
    "browser.enabled": False,
    "sandbox.fuse": False,
    "skills.defaultMode": "off",
    "ssh.agentForwardingEnabled": False,
    "model.server.enabled": False,
    "telemetry.disabled": True,
}
MIN_FREE_DISK_GB = 25.0

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


_STATUS_RUNNING_RE = re.compile(r"^\s*Status:\s*(?:●\s*)?running\s*$", re.MULTILINE | re.IGNORECASE)


def _default_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - explicit arg list, never shell=True
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def sbx_state_dir() -> Path:
    """Return the host directory holding `sbx` state (defaults to LocalAppData)."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "DockerSandboxes"
    return Path.home() / ".docker" / "sandboxes"


def free_disk_gb(path: Path) -> float:
    """Return free gigabytes on the filesystem containing `path` (or its nearest ancestor)."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    return usage.free / (1024**3)


def free_ram_gb() -> float | None:
    """Return available host RAM in GiB, or None if unavailable."""
    if sys.platform == "win32":

        class _MemStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("sullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        status = _MemStatus()
        status.dwLength = ctypes.sizeof(_MemStatus)
        windll = getattr(ctypes, "windll", None)
        if windll is not None and windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return float(status.ullAvailPhys) / (1024**3)
        return None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemAvailable:"):
                kb = int(line.split()[1])
                return kb / (1024**2)
    return None


def parse_settings_json(raw: str) -> dict[str, Any]:
    """Parse `sbx settings ls --json` output into `{key: value}`."""
    data: Any = json.loads(raw)
    items: list[Any]
    if isinstance(data, dict):
        typed = cast(dict[str, Any], data)
        raw_settings = typed.get("settings")
        if isinstance(raw_settings, list):
            items = cast(list[Any], raw_settings)
        else:
            return {str(k): v for k, v in typed.items()}
    elif isinstance(data, list):
        items = cast(list[Any], data)
    else:
        raise ValueError("unexpected settings JSON shape")
    result: dict[str, Any] = {}
    for item in items:
        if isinstance(item, dict):
            entry = cast(dict[str, Any], item)
            if "key" in entry:
                result[str(entry["key"])] = entry.get("value")
    return result


def check_global_deny_all(raw_policy_json: str) -> CheckOutcome:
    """Verify `default-deny-all` is active and no global network allow rule exists."""
    try:
        data: Any = json.loads(raw_policy_json)
    except json.JSONDecodeError as exc:
        return CheckOutcome("sbx_policy", False, f"invalid policy JSON: {exc}")
    rules_raw = cast(dict[str, Any], data).get("rules") if isinstance(data, dict) else None
    if not isinstance(rules_raw, list):
        return CheckOutcome("sbx_policy", False, "missing rules list in policy JSON")
    has_deny_all = False
    for raw_rule in cast(list[Any], rules_raw):
        if not isinstance(raw_rule, dict):
            continue
        rule = cast(dict[str, Any], raw_rule)
        if rule.get("scope") != "global" or rule.get("status") != "active":
            continue
        if rule.get("resource_type") != "network":
            continue
        if rule.get("decision") == "allow":
            return CheckOutcome(
                "sbx_policy",
                False,
                f"global network allow rule active: {rule.get('id') or rule.get('resources')}",
            )
        if rule.get("id") == "default-deny-all" and rule.get("decision") == "deny":
            has_deny_all = True
    if not has_deny_all:
        return CheckOutcome("sbx_policy", False, "global default-deny-all rule is not active")
    return CheckOutcome("sbx_policy", True, "global deny-all policy active")


def check_sandbox_health(
    *,
    run: CommandRunner | None = None,
    sbx_path: str | None = None,
    state_dir: Path | None = None,
    min_disk_gb: float = MIN_FREE_DISK_GB,
    disk_gb_fn: Callable[[Path], float] = free_disk_gb,
    ram_gb_fn: Callable[[], float | None] = free_ram_gb,
) -> HealthReport:
    """Check `sbx` daemon status, secure settings, global policy, free disk, and free RAM."""
    outcomes: list[CheckOutcome] = []
    if run is None and not sbx_path:
        raise ValueError("sbx_path is required when run is None")
    exe = sbx_path or "sbx"
    runner = run or _default_run

    daemon = runner([exe, "--no-input", "daemon", "status"])
    daemon_ok = daemon.returncode == 0 and bool(_STATUS_RUNNING_RE.search(daemon.stdout))
    outcomes.append(
        CheckOutcome(
            "sbx_daemon",
            daemon_ok,
            "running" if daemon_ok else (daemon.stderr or daemon.stdout).strip() or "not running",
        )
    )

    settings_res = runner([exe, "--no-input", "settings", "ls", "--json"])
    if settings_res.returncode != 0:
        outcomes.append(
            CheckOutcome("sbx_settings", False, settings_res.stderr.strip() or "settings ls failed")
        )
    else:
        try:
            settings = parse_settings_json(settings_res.stdout)
            mismatches = [
                f"{k}={settings.get(k)!r} (want {v!r})"
                for k, v in REQUIRED_SETTINGS.items()
                if settings.get(k) != v
            ]
            if mismatches:
                outcomes.append(CheckOutcome("sbx_settings", False, "; ".join(mismatches)))
            else:
                outcomes.append(
                    CheckOutcome("sbx_settings", True, "all required settings in force")
                )
        except (ValueError, json.JSONDecodeError) as exc:
            outcomes.append(CheckOutcome("sbx_settings", False, f"invalid settings JSON: {exc}"))

    policy_res = runner([exe, "--no-input", "policy", "ls", "--json"])
    if policy_res.returncode != 0:
        outcomes.append(
            CheckOutcome("sbx_policy", False, policy_res.stderr.strip() or "policy ls failed")
        )
    else:
        outcomes.append(check_global_deny_all(policy_res.stdout))

    target_dir = state_dir or sbx_state_dir()
    try:
        avail_disk = disk_gb_fn(target_dir)
        disk_ok = avail_disk >= min_disk_gb
        outcomes.append(
            CheckOutcome(
                "sbx_disk",
                disk_ok,
                f"{avail_disk:.1f} GB free at {target_dir} (need >= {min_disk_gb:.0f} GB)",
            )
        )
    except OSError as exc:
        outcomes.append(CheckOutcome("sbx_disk", False, f"disk check failed: {exc}"))

    avail_ram = ram_gb_fn()
    ram_detail = f"{avail_ram:.2f} GB free" if avail_ram is not None else "unavailable"
    outcomes.append(CheckOutcome("host_ram", True, ram_detail))

    return HealthReport(tuple(outcomes))
