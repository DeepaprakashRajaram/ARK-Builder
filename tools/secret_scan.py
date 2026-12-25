"""Scan tracked or staged repository content for accidental secrets."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")),
    ("OpenRouter API key", re.compile(r"sk-or-v1-[A-Za-z0-9]{16,}")),
    ("OpenAI API key", re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")),
    ("Google API key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    (
        "GitHub token",
        re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"),
    ),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("PyPI token", re.compile(r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{16,}")),
    (
        "JSON Web Token",
        re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]


def _git_root(cwd: Path) -> Path:
    res = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip())
    return cwd


def _git_paths(repo_root: Path, staged_only: bool) -> list[str]:
    cmd = (
        ["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"]
        if staged_only
        # B9c: new files too, before they are staged (ignored ones such as `.ark/` are not).
        else ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    )
    res = subprocess.run(cmd, cwd=repo_root, capture_output=True, check=True)
    return [p.decode("utf-8", errors="surrogateescape") for p in res.stdout.split(b"\x00") if p]


def scan_bytes(rel_path: str, raw: bytes) -> list[str]:
    """Return secret findings for a single file's raw bytes.

    Every pattern is plain ASCII, so the file's encoding does not matter. Dropping NUL bytes
    turns UTF-16 text back into ASCII, and Latin-1 can decode any byte. No file is skipped.
    """
    text = raw.replace(b"\x00", b"").decode("latin-1")
    findings: list[str] = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(line):
                findings.append(f"{rel_path}:{lineno}: potential {label}")
    return findings


def scan_files(repo_root: Path, files: list[Path]) -> list[str]:
    """Scan on-disk files for secrets."""
    findings: list[str] = []
    for path in files:
        if not path.is_file():
            continue
        rel = path.relative_to(repo_root).as_posix()
        findings.extend(scan_bytes(rel, path.read_bytes()))
    return findings


def scan_staged(repo_root: Path, paths: list[str]) -> list[str]:
    """Scan staged git index contents (never on-disk files) for secrets."""
    findings: list[str] = []
    for rel in paths:
        res = subprocess.run(
            ["git", "show", f":{rel}"],
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
        if res.returncode != 0:
            continue
        findings.extend(scan_bytes(rel, res.stdout))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan repository files for secrets.")
    parser.add_argument("--staged", action="store_true", help="Scan staged index content only.")
    args = parser.parse_args()

    repo_root = _git_root(Path.cwd())
    paths = _git_paths(repo_root, staged_only=args.staged)
    findings = (
        scan_staged(repo_root, paths)
        if args.staged
        else scan_files(repo_root, [repo_root / p for p in paths])
    )
    if findings:
        for item in findings:
            print(f"SECRET SCAN BLOCKED: {item}", file=sys.stderr)
        return 1
    print(f"Secret scan passed ({len(paths)} files checked).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
