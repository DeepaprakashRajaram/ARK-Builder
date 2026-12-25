"""Find committed secrets; report them masked."""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import sys
from pathlib import Path

PATTERNS = (
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)


def files_under(path: Path) -> list[Path]:
    if path.is_symlink():
        return []
    if path.is_file():
        return [path]
    found: list[Path] = []
    for root, dirs, names in os.walk(path, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            child = Path(root) / name
            if not child.is_symlink() and child.is_file():
                found.append(child)
    return found


def scan(path: Path) -> list[tuple[int, str, str]]:
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        raise ValueError("binary")
    out: list[tuple[int, str, str]] = []
    for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
        for kind, pattern in PATTERNS:
            for m in pattern.finditer(line):
                out.append((number, kind, m.group(0)[:4] + "****"))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="leakscan")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    if not args.paths:
        print("leakscan: give at least one PATH", file=sys.stderr)
        return 2
    findings: list[tuple[str, int, str, str]] = []
    for given in args.paths:
        path = Path(given)
        if not path.exists() and not path.is_symlink():
            print(f"leakscan: cannot read {given}", file=sys.stderr)
            return 2
        for file in files_under(path):
            name = file.as_posix()
            if any(fnmatch.fnmatch(name, g) for g in args.exclude):
                continue
            try:
                for line, kind, masked in scan(file):
                    findings.append((name, line, kind, masked))
            except ValueError:
                print(f"leakscan: skipped binary {name}", file=sys.stderr)
            except OSError as exc:
                print(f"leakscan: cannot read {name}: {exc.strerror}", file=sys.stderr)
    for name, line, kind, masked in sorted(findings):
        print(f"{name}:{line}: {kind}: {masked}")
    return 1 if findings else 0
