"""Docker Sandboxes (`sbx`) adapter and health checks (S1.4)."""

from .doctor import check_sandbox_health, free_disk_gb, free_ram_gb, sbx_state_dir
from .provider import DEFAULT_SHELL_KIT, SbxRunner, SbxSandbox, SbxSandboxProvider

__all__ = [
    "DEFAULT_SHELL_KIT",
    "SbxRunner",
    "SbxSandbox",
    "SbxSandboxProvider",
    "check_sandbox_health",
    "free_disk_gb",
    "free_ram_gb",
    "sbx_state_dir",
]
