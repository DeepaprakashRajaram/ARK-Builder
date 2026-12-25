"""Write a pack's browser lock: Debian's headless Chromium and the libraries it needs (B5b).

With `--roots`, the same for another kit: B10b's desktop kit is Debian's Tk and
Xvfb (a virtual display), for a desktop app's tests:

    uv run python tools/lock_browser.py --installed kit.txt \
        --roots libtk8.6,xvfb,fonts-dejavu-core,fontconfig-config \
        packs/python/desktop-lock.json


The sandbox kit is Debian 13 ("trixie") with none of Chromium's libraries, and
it cannot install packages while ARK runs. So ARK delivers them: this tool
reads Debian's package index for trixie (main, amd64) from deb.debian.org,
checks the index against the SHA-256 that `InRelease` lists for it, and
resolves the dependency closure of the roots. It leaves out what the kit
already has (`--installed`, the kit's `dpkg-query -W` output). It writes each
package's URL and SHA-256. ARK fetches the `.deb` files on the host, checks
each one, and unpacks them in the sandbox with `dpkg-deb -x`, offline. No
maintainer script ever runs.

Run once per update, then commit the lock:

    uv run python tools/lock_browser.py --installed kit.txt packs/python/browser-lock.json

`InRelease` is not checked against Debian's signing key here (that needs the
keyring); the index comes over HTTPS from Debian's own host, and the lock pins
every file by SHA-256 from then on.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import re
import sys
import urllib.request
from pathlib import Path

MIRROR = "https://deb.debian.org/debian"
SUITES = ("trixie", "trixie-updates")
SECURITY = "https://security.debian.org/debian-security"
ROOTS = ("chromium-headless-shell", "fonts-dejavu-core", "fontconfig-config")
#: Never unpacked: the kit's own C library and anything that needs a running system.
SKIP = frozenset({"libc6", "libc-bin", "base-files", "dpkg", "debconf", "adduser", "systemd"})
#: GPU drivers: Chromium loads them only when it has a GPU, and runs with
#: `--disable-gpu` here. They are about 45 MB of the 165.
GPU_ONLY = frozenset({"libgl1-mesa-dri", "mesa-libgallium", "libllvm19", "libz3-4"})


def fetch(url: str) -> bytes:
    if not url.startswith(("https://deb.debian.org/", "https://security.debian.org/")):
        raise SystemExit(f"not a Debian address: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "ARK-browser-lock/0.1"})  # noqa: S310 - https Debian hosts only
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 - fixed https hosts
        return resp.read()


def index(base: str, suite: str) -> str:
    """The suite's `Packages` text, checked against the SHA-256 its InRelease lists."""
    release = fetch(f"{base}/dists/{suite}/InRelease").decode("utf-8")
    path = "main/binary-amd64/Packages.xz"
    match = re.search(rf"^ ([0-9a-f]{{64}})\s+\d+\s+{re.escape(path)}$", release, re.M)
    if match is None:
        raise SystemExit(f"{suite}: InRelease lists no SHA-256 for {path}")
    data = fetch(f"{base}/dists/{suite}/{path}")
    if hashlib.sha256(data).hexdigest() != match.group(1):
        raise SystemExit(f"{suite}: Packages.xz does not match InRelease")
    return lzma.decompress(data).decode("utf-8")


def parse(text: str, base: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for block in text.split("\n\n"):
        fields: dict[str, str] = {}
        key = ""
        for line in block.splitlines():
            if line.startswith(" ") and key:
                fields[key] += " " + line.strip()
            elif ":" in line:
                key, _, value = line.partition(":")
                fields[key] = value.strip()
        name = fields.get("Package")
        if name:
            fields["_base"] = base
            out[name] = fields  # later suites override earlier ones
    return out


def provides(packages: dict[str, dict[str, str]]) -> dict[str, str]:
    """Virtual package -> the first real package that provides it."""
    out: dict[str, str] = {}
    for name, fields in sorted(packages.items()):
        for item in fields.get("Provides", "").split(","):
            virtual = item.strip().split(" ")[0]
            if virtual:
                out.setdefault(virtual, name)
    return out


def closure(
    packages: dict[str, dict[str, str]], installed: set[str], roots: tuple[str, ...]
) -> list[str]:
    virtual = provides(packages)
    wanted: list[str] = []
    seen: set[str] = set()
    todo = list(roots)
    while todo:
        name = todo.pop(0)
        if name in seen:
            continue
        seen.add(name)
        if name in installed or name in SKIP or name in GPU_ONLY:
            continue
        if name not in packages:
            if name in virtual:
                todo.append(virtual[name])
                continue
            raise SystemExit(f"no package {name!r} in the index")
        wanted.append(name)
        for group in packages[name].get("Depends", "").split(","):
            choices = [c.strip().split(" ")[0].split(":")[0] for c in group.split("|")]
            choices = [c for c in choices if c]
            if not choices or any(c in installed for c in choices):
                continue
            pick = next((c for c in choices if c in packages), choices[0])
            todo.append(pick)
    return sorted(wanted)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--installed", required=True, help="the kit's dpkg-query -W output")
    ap.add_argument("--roots", default=",".join(ROOTS), help="packages to lock, comma-separated")
    ap.add_argument("out", nargs="+", help="lock files to write")
    args = ap.parse_args()
    installed = {
        line.split()[0].split(":")[0]  # `libc6:amd64` is `libc6`
        for line in Path(args.installed).read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    packages: dict[str, dict[str, str]] = {}
    for suite in SUITES:
        packages.update(parse(index(MIRROR, suite), MIRROR))
    packages.update(parse(index(SECURITY, "trixie-security"), SECURITY))
    roots = tuple(r.strip() for r in str(args.roots).split(",") if r.strip())
    names = closure(packages, installed, roots)
    lock = {
        "distribution": "debian trixie amd64",
        "roots": list(roots),
        "packages": [
            {
                "name": n,
                "version": packages[n]["Version"],
                "url": f"{packages[n]['_base']}/{packages[n]['Filename']}",
                "sha256": packages[n]["SHA256"],
                "size": int(packages[n]["Size"]),
            }
            for n in names
        ],
    }
    total = sum(p["size"] for p in lock["packages"])  # type: ignore[union-attr]
    text = json.dumps(lock, indent=2) + "\n"
    for out in args.out:
        Path(out).write_text(text, encoding="utf-8", newline="\n")  # LF on Windows too
    print(f"{len(names)} packages, {total / 1e6:.1f} MB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
