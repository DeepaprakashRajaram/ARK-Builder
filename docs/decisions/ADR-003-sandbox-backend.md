# ADR-003: Docker Sandboxes as the isolation backend, gVisor as the documented fallback

## Status
Accepted (2026-12-17), on the evidence in [spike S0.2](../spikes/S0.2-sandbox.md).

## Date
2026-12-17

## Context
Generated code and third-party packages must not reach the host. The target is Windows 11 **Home** with 15 GB of RAM. Facts that matter:

- Windows Sandbox is not available on Home.
- WSL2 distros share one kernel, and the user has other distros. A dedicated distro is not a VM boundary between them.
- The user's Ubuntu distro mounts all Windows drives read-write.
- Windows Hypervisor Platform is currently disabled. `sbx` requires it.

## Decision
Use Docker Sandboxes (`sbx`) behind the `SandboxProvider` port. Each sandbox is a microVM with its own kernel, and outbound traffic passes a host proxy with deny-by-default rules. Use agent-less `shell` sandboxes with no workspace mount, an explicit memory limit and the `deny-all` network preset.

Build **one** adapter. The fallback is designed but not built unless the spike fails.

**S0.2 result (2026-12-17):** `sbx` v0.57.0 passed every condition on this Windows 11 Home laptop — SEC-01 to SEC-06, command overhead p95 308 ms, warm start 1.7 s, faithful exit codes, a busy sandbox reaped in 0.4 s, and the 4 GB cap OOM-killing a memory bomb while the host stayed usable. The fallback is not built. Three build notes came out of it: size the sandbox at **3 GB** on this machine because guest RAM is drawn from host RAM; the daemon must be started from an interactive host shell, not the agent's sandboxed Bash; and the `self_test` must check an actual data round-trip (a bare TCP `connect()` succeeds at the proxy and misleads). Details and the WSL-automount finding are in the spike report.

**The spike must show, on this laptop:** it works on Windows 11 Home; SEC-01 to SEC-06 pass; trivial command overhead is 1.5 s or less at p95; a sandbox starts in 60 s or less; commands run unattended with reliable exit codes; a 4 GB cap holds.

**Fallback:** Docker Engine with gVisor (`runsc`, systrap platform) in a dedicated WSL2 distro, an internal-only network and a small allowlisting proxy. It must pass the same tests. Its boundary is weaker, because a gVisor escape lands in the kernel shared by all WSL distros.

## Alternatives considered

### Firecracker in WSL2
- Pros: strong isolation; `/dev/kvm` is present here
- Cons: we would build and maintain images, networking, file transfer and lifecycle, all on nested virtualization
- Rejected: a product of its own

### Plain Docker containers
- Pros: already installed, simple
- Cons: shared kernel, and the research is right that this is not enough for untrusted code
- Rejected

### Hosted sandboxes (E2B, Modal, cloud `sbx`)
- Pros: no local memory cost
- Cons: project code goes to another company; running cost; needs a connection for every command
- Rejected for v1. This is the next option if both local choices fail.

## Consequences
- ARK does not have to write an egress proxy or VM management.
- The user must enable a Windows feature (administrator rights, probably a restart) and sign in to Docker.
- `sbx` is proprietary and still changing. The port, contract tests and pinned version limit the damage.
- Several defaults are unsafe for ARK: live workspace mount, half of host memory, shared skills. [ARCHITECTURE §8.2](../../ARCHITECTURE.md#82-sandbox-configuration) lists the required settings, and a self-test verifies behavior.

## Sources
- [Install requirements](https://docs.docker.com/ai/sandboxes/install.md), [security model](https://docs.docker.com/ai/sandboxes/security.md), [architecture](https://docs.docker.com/ai/sandboxes/architecture.md), [create flags](https://docs.docker.com/reference/cli/sbx/create/)
- [gVisor platform guide](https://gvisor.dev/docs/architecture_guide/platforms/)
- [Docker on the shared WSL kernel](https://docs.docker.com/desktop/features/wsl.md)
