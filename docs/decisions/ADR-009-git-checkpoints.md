# ADR-009: Host-owned Git repository, updated only with validated files

## Status
Accepted

## Date
2026-12-17

## Context
Rollback needs a reliable record of good states. Files in the sandbox are untrusted, and Git runs programs named in hooks and configuration. Sharing a live directory with the sandbox would put hostile files straight onto the host.

## Decision
- The project repository lives on the host and only ARK writes to it during a run.
- During an attempt, files live in the build sandbox. At the end ARK copies them out, validates them and creates a candidate commit under `refs/ark/candidates/<attempt>` without touching the working folder checkout (`hash-object --no-filters`, temporary index, `commit-tree`, `update-ref`), then reads the candidate back byte for byte.
- `accept` moves the branch first (compare-and-swap against `expected_tip`), then syncs the project folder and updates `refs/ark/worktree`. If a crash leaves `refs/ark/worktree` behind the tip, recovery finishes syncing only files matching either commit and never overwrites user edits.
- `rollback` accepts only an ancestor of the tip and records the old tip at `refs/ark/replaced/<n>` before moving the branch. `set_aside` saves user files at `refs/ark/user/<n>` and reads them back before restoring the tip, refusing if any symlink, junction, or nested repository cannot be saved.
- `archive` builds the tar from `ls-tree` and `cat-file` (never `git archive`), omitting `.gitattributes` and `.gitmodules` while carrying ARK's copies forward when staging.
- Git runs by absolute path with a clean allow-listed environment (`GIT_CONFIG_NOSYSTEM=1`, empty `GIT_CONFIG_GLOBAL`, `GIT_TERMINAL_PROMPT=0`), empty `core.hooksPath`, `core.fsmonitor=false`, `core.symlinks=false`, `core.autocrlf=false`, `core.longpaths=true`, `commit.gpgSign=false`, `protocol.allow=never`, `gc.auto=0`, and `core.fsync=all`. Repositories with non-allow-listed `.git/config` keys or a `.git` file/link are refused, and writing to the project folder never follows symlinks or junctions.

## Alternatives considered

### Mount the project into the sandbox
- Pros: no copying; the `sbx` default
- Cons: unverified files appear on the host immediately, including ones that editors and tools run automatically
- Rejected

### `sbx --clone` mode
- Pros: the host repository is read-only to the sandbox
- Cons: commits are fetched from a repository the sandbox controls, and behavior ties us to one vendor
- Rejected

### VM snapshots for rollback
- Pros: captures installed packages too
- Cons: vendor-specific and large; lockfiles already make environments repeatable
- Rejected

## Consequences
- Three rollback levels with one mechanism each ([ARCHITECTURE §6.2](../../ARCHITECTURE.md#62-rollback-levels)).
- Files are copied twice per attempt, which is cheap at v1 project sizes.
- The export validator is security-critical and needs complete branch coverage.
