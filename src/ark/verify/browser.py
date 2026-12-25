"""A headless browser for web app tests, delivered offline (B5b).

The sandbox kit is Debian 13 with none of Chromium's libraries. The pack's
`browser-lock.json` (written by `tools/lock_browser.py`) pins Debian's own
`chromium-headless-shell` and every library it needs by SHA-256, from
`deb.debian.org` or `security.debian.org`.

- `fetch_browser`: on the host, each `.deb` is downloaded once into a cache and
  checked against its SHA-256 every time it is used.
- `deliver_browser`: in the sandbox, with no network, each package is unpacked
  with `dpkg-deb -x` under `BROWSER_DIR` (no maintainer script runs), and ARK
  writes a launcher, `BROWSER_DIR/chromium`, that sets the library path and
  fonts and passes the flags a sandboxed headless browser needs.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from ark.domain.intake import as_list, as_object
from ark.domain.ports import Sandbox
from ark.domain.values import Command, Exited

from .npm_tools import NpmTool, fetch_tarballs, parse_tools_lock, unpack_tarballs
from .pack import PackError, StackPack
from .wheelhouse import UrlOpener, fetch_wheelhouse, read_capped
from .wheelhouse import _default_urlopen as default_urlopen  # pyright: ignore[reportPrivateUsage]

BROWSER_DIR = "/tmp/ark-browser"  # noqa: S108 - inside the sandbox, outside /workspace
LAUNCHER = f"{BROWSER_DIR}/chromium"
HOSTS = frozenset({"deb.debian.org", "security.debian.org"})
_NAME = re.compile(r"^[a-z0-9][a-z0-9.+-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_TOTAL_BYTES = 400 * 1024 * 1024


@dataclass(frozen=True)
class DebPackage:
    name: str
    version: str
    url: str
    sha256: str
    size: int

    @property
    def file_name(self) -> str:
        return f"{self.name}_{self.sha256[:16]}.deb"


def parse_browser_lock(path: Path) -> tuple[DebPackage, ...]:
    """Read and check a pack's browser lock."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PackError(f"cannot read browser lock {path}: {exc}") from exc
    top = as_object(raw)
    entries = as_list(top.get("packages")) if top is not None else None
    if not entries:
        raise PackError(f"{path}: expected an object with a non-empty 'packages' list")
    out: list[DebPackage] = []
    for item in entries:
        entry = as_object(item) or {}
        name, version, url, sha = (
            str(entry.get(k) or "") for k in ("name", "version", "url", "sha256")
        )
        size = entry.get("size")
        parsed = urlparse(url)
        if not _NAME.fullmatch(name) or not version or not isinstance(size, int):
            raise PackError(f"{path}: bad package entry {name!r}")
        if parsed.scheme != "https" or parsed.hostname not in HOSTS or not url.endswith(".deb"):
            raise PackError(f"{path}: {name} must be a .deb from Debian's own hosts")
        if not _SHA256.fullmatch(sha):
            raise PackError(f"{path}: {name} needs a sha256")
        out.append(DebPackage(name, version, url, sha, size))
    if len({p.name for p in out}) != len(out):
        raise PackError(f"{path}: a package is listed twice")
    if sum(p.size for p in out) > MAX_TOTAL_BYTES:
        raise PackError(f"{path}: the browser is larger than {MAX_TOTAL_BYTES} bytes")
    return tuple(out)


def default_cache_dir() -> Path:
    """`~/.ark/browser`: the hash-checked browser packages."""
    return Path.home() / ".ark" / "browser"


def fetch_browser(
    lock: Path, cache_dir: Path, *, url_opener: UrlOpener = default_urlopen
) -> tuple[Path, ...]:
    """Each locked package in `cache_dir`, downloaded if missing; SHA-256 checked every time."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for pkg in parse_browser_lock(lock):
        dest = cache_dir / pkg.file_name
        if dest.is_file():
            if hashlib.sha256(dest.read_bytes()).hexdigest() != pkg.sha256:
                dest.unlink(missing_ok=True)
                raise PackError(f"cached {dest.name} does not match its locked sha256")
            out.append(dest)
            continue
        req = urllib.request.Request(pkg.url)  # noqa: S310 (https and host checked)
        with url_opener(req, 300.0) as resp:
            data = read_capped(resp, pkg.size, f"{pkg.name} {pkg.version}")  # its locked size
        if hashlib.sha256(data).hexdigest() != pkg.sha256:
            raise PackError(f"{pkg.name} {pkg.version}: the download does not match its sha256")
        part = dest.with_suffix(".part")
        part.write_bytes(data)
        part.replace(dest)
        out.append(dest)
    return tuple(out)


#: Fonts from the unpacked packages only, with a cache outside /workspace.
FONTS_CONF = f"""<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>{BROWSER_DIR}/usr/share/fonts</dir>
  <cachedir>{BROWSER_DIR}/fontcache</cachedir>
</fontconfig>
"""

#: The headless shell with the library path, fonts and the flags a sandbox needs:
#: no setuid sandbox inside a container, no GPU, and no shared-memory limits.
LAUNCHER_SCRIPT = f"""#!/bin/sh
lib="{BROWSER_DIR}/usr/lib/x86_64-linux-gnu"
export LD_LIBRARY_PATH="$lib:$lib/pulseaudio:{BROWSER_DIR}/usr/lib/chromium"
export FONTCONFIG_FILE="{BROWSER_DIR}/fonts.conf"
export HOME="{BROWSER_DIR}/home"
exec "{BROWSER_DIR}/usr/lib/chromium/chromium-headless-shell" \\
  --no-sandbox --disable-gpu --disable-dev-shm-usage --no-first-run "$@"
"""


def deliver_browser(packages: tuple[Path, ...], sandbox: Sandbox) -> None:
    """Unpack the checked packages under `BROWSER_DIR` and write the launcher, offline."""
    staging = ".ark-browser-staging.tmp"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        files = [(f"{staging}/{p.name}", p.read_bytes()) for p in packages]
        files += [
            (f"{staging}/fonts.conf", FONTS_CONF.encode("utf-8")),
            (f"{staging}/chromium", LAUNCHER_SCRIPT.encode("utf-8")),
        ]
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith("/chromium") else 0o644
            tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    src = f"/workspace/{staging}"
    script = (
        f'rm -rf "{BROWSER_DIR}" && mkdir -p "{BROWSER_DIR}/home" "{BROWSER_DIR}/fontcache" && '
        f'for f in "{src}"/*.deb; do dpkg-deb -x "$f" "{BROWSER_DIR}" || exit 1; done && '
        f'cp "{src}/fonts.conf" "{src}/chromium" "{BROWSER_DIR}/" && chmod 755 "{LAUNCHER}"; '
        f'code=$?; rm -rf "{src}"; exit $code'
    )
    res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=300))
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"failed to unpack the browser into {BROWSER_DIR!r}: {res}")


DRIVER_WHEELS = f"{BROWSER_DIR}-wheels"
#: The Python driver has its own folder: `pip --target` into the tools folder
#: would replace its `bin/` (the B5b probe lost Ruff's binary that way).
DRIVER_DIR = f"{BROWSER_DIR}-py"
#: Playwright's bundled Node needs libatomic, which the kit lacks; the pack's
#: own Node from the tools wheel runs the driver instead.
TOOLS_NODE = "/tmp/ark-tools/nodejs_wheel/bin/node"  # noqa: S108
BROWSER_ENV = "ARK_BROWSER"
AXE_ENV = "ARK_AXE"
AXE_FILE = f"{BROWSER_DIR}/node_modules/axe-core/axe.min.js"


#: B10b: the desktop kit (Debian's Tk and Xvfb) and the X server's fixed `xkbcomp` folder.
DESKTOP_DIR = "/tmp/ark-desktop"  # noqa: S108
XKB_BIN = "/tmp/xkb"  # noqa: S108 (8 bytes, as `/usr/bin`, which it replaces)
DESKTOP_FONTS_CONF = FONTS_CONF.replace(BROWSER_DIR, DESKTOP_DIR)
#: Debian's Xvfb runs `/usr/bin/xkbcomp`, a path compiled in, and the sandbox cannot
#: write /usr/bin. The one `/usr/bin` string (next to the XKB data path) becomes
#: `/tmp/xkb`, where the unpacked `xkbcomp` is linked; anything else is refused.
_RELOCATE_XKBCOMP = r"""
import sys
path = sys.argv[1]
data = open(path, "rb").read()
old = b"\x00/usr/bin\x00/usr/share/X11/xkb\x00"
if data.count(old) != 1:
    sys.exit(f"Xvfb: expected one xkbcomp folder, found {data.count(old)}")
open(path, "wb").write(data.replace(old, b"\x00/tmp/xkb\x00/usr/share/X11/xkb\x00"))
"""


def deliver_desktop(packages: tuple[Path, ...], sandbox: Sandbox) -> None:
    """Unpack Tk, Xvfb and their libraries under `DESKTOP_DIR`, offline (B10b)."""
    staging = ".ark-desktop-staging.tmp"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        files = [(f"{staging}/{p.name}", p.read_bytes()) for p in packages]
        files += [
            (f"{staging}/fonts.conf", DESKTOP_FONTS_CONF.encode("utf-8")),
            (f"{staging}/relocate.py", _RELOCATE_XKBCOMP.encode("utf-8")),
        ]
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    sandbox.put(buf.getvalue())
    src = f"/workspace/{staging}"
    script = (
        f'rm -rf "{DESKTOP_DIR}" "{XKB_BIN}" && mkdir -p "{DESKTOP_DIR}/fontcache" "{XKB_BIN}" && '
        f'for f in "{src}"/*.deb; do dpkg-deb -x "$f" "{DESKTOP_DIR}" || exit 1; done && '
        f'python3 -I "{src}/relocate.py" "{DESKTOP_DIR}/usr/bin/Xvfb" && '
        f'ln -s "{DESKTOP_DIR}/usr/bin/xkbcomp" "{XKB_BIN}/xkbcomp" && '
        f'cp "{src}/fonts.conf" "{DESKTOP_DIR}/"; code=$?; rm -rf "{src}"; exit $code'
    )
    res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=300))
    if not isinstance(res, Exited) or res.code != 0:
        raise PackError(f"failed to unpack the desktop kit into {DESKTOP_DIR!r}: {res}")


#: What a desktop app's test and type-check commands need: Tk's libraries, its
#: scripts, the fonts, and where ARK's helper finds Xvfb and the keyboard data.
DESKTOP_ENV = (
    f"LD_LIBRARY_PATH={DESKTOP_DIR}/usr/lib/x86_64-linux-gnu",
    f"TCL_LIBRARY={DESKTOP_DIR}/usr/share/tcltk/tcl8.6",
    f"TK_LIBRARY={DESKTOP_DIR}/usr/share/tcltk/tk8.6",
    f"FONTCONFIG_FILE={DESKTOP_DIR}/fonts.conf",
    f"ARK_XVFB={DESKTOP_DIR}/usr/bin/Xvfb",
    f"ARK_XKB={DESKTOP_DIR}/usr/share/X11/xkb",
)


@dataclass(frozen=True)
class BrowserKit:
    """Everything a web app's browser tests need, fetched and checked on the host.

    B10b: a desktop app's kit is one too, with only `desktop` (Tk and Xvfb).
    """

    packages: tuple[Path, ...]  # Debian packages: Chromium and its libraries
    wheels: tuple[Path, ...] = ()  # Python: the Playwright driver's wheels
    requirements: Path | None = None
    npm: tuple[tuple[NpmTool, Path], ...] = ()  # TypeScript: playwright-core
    assets: tuple[tuple[NpmTool, Path], ...] = ()  # axe-core
    desktop: tuple[Path, ...] = ()  # B10b: Debian packages: Tk, Xvfb and their libraries


def browser_kit(pack: StackPack, wheelhouse: Path, cache_dir: Path | None = None) -> BrowserKit:
    """The pack's browser and driver, fetched once and checked every time."""
    if pack.browser_lock is None:
        raise PackError("this pack has no browser for web app tests")
    cache = cache_dir or default_cache_dir()
    packages = fetch_browser(pack.browser_lock, cache)
    assets: tuple[tuple[NpmTool, Path], ...] = ()
    if pack.browser_assets is not None:
        assets = fetch_tarballs(parse_tools_lock(pack.browser_assets), cache / "npm")
    if pack.browser_requirements is not None:
        wheels = tuple(fetch_wheelhouse(pack.browser_requirements, wheelhouse))
        return BrowserKit(packages, wheels, pack.browser_requirements, assets=assets)
    if pack.browser_npm_lock is None:
        raise PackError("this pack's browser has no driver")
    npm = fetch_tarballs(parse_tools_lock(pack.browser_npm_lock), cache / "npm")
    return BrowserKit(packages, npm=npm, assets=assets)


def desktop_kit(pack: StackPack, cache_dir: Path | None = None) -> BrowserKit:
    """A desktop app's kit (B10b): Tk and Xvfb, fetched once and checked every time."""
    if pack.desktop_lock is None:
        raise PackError("this pack has no desktop kit for desktop app tests")
    return BrowserKit(
        (), desktop=fetch_browser(pack.desktop_lock, cache_dir or default_cache_dir())
    )


def install_browser(pack: StackPack, kit: BrowserKit, sandbox: Sandbox) -> None:
    """Deliver the browser and its driver (or the desktop kit) into the sandbox, offline."""
    if kit.desktop:
        deliver_desktop(kit.desktop, sandbox)
    if kit.packages:
        deliver_browser(kit.packages, sandbox)
    if kit.requirements is not None:
        staging = ".ark-driver-staging.tmp"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            files = [(f"{staging}/{w.name}", w.read_bytes()) for w in kit.wheels]
            files.append((f"{staging}/requirements.txt", kit.requirements.read_bytes()))
            for name, data in files:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        sandbox.put(buf.getvalue())
        target = DRIVER_DIR
        script = (
            f'rm -rf "{DRIVER_WHEELS}" && mv "/workspace/{staging}" "{DRIVER_WHEELS}" && '
            f"python3 -P -m pip install --no-index --find-links {DRIVER_WHEELS} --require-hashes "
            f"--only-binary=:all: --no-deps --disable-pip-version-check --target {target} "
            f"-r {DRIVER_WHEELS}/requirements.txt"
        )
        res = sandbox.exec(Command(argv=("sh", "-c", script), timeout_s=300))
        if not isinstance(res, Exited) or res.code != 0:
            raise PackError(f"failed to install the browser driver: {res}")
    if kit.assets:
        listing = [(tool.name, path.name) for tool, path in kit.assets]
        paths = [path for _, path in kit.assets]
        unpack_tarballs(listing, paths, sandbox, BROWSER_DIR, clear=f"{BROWSER_DIR}/node_modules")
    for tool, path in kit.npm:
        # In the project's node_modules, which ARK never exports, so tests can import it.
        target = f"/workspace/node_modules/{tool.name}"
        unpack_tarballs([(tool.name, path.name)], [path], sandbox, "/workspace", clear=target)


def with_browser(
    argv: tuple[str, ...], pack: StackPack, *, desktop: bool = False
) -> tuple[str, ...]:
    """A check command that can use the browser: `$ARK_BROWSER`, and Python's driver.

    For Python, the driver's folder goes first on `PYTHONPATH` and Playwright
    runs on the tools' Node. For TypeScript, the driver is in `node_modules`.
    With `desktop` (B10b), the desktop kit's settings instead.
    """
    if desktop:
        if argv[:1] == ("env",):
            return ("env", *DESKTOP_ENV, *argv[1:])
        return ("env", *DESKTOP_ENV, *argv)
    settings: list[str] = []
    command = list(argv)
    if argv[:1] == ("env",):
        i = 1
        while i < len(argv) and "=" in argv[i] and not argv[i].startswith("-"):
            i += 1
        settings, command = list(argv[1:i]), list(argv[i:])
    out = [f"{BROWSER_ENV}={LAUNCHER}", f"{AXE_ENV}={AXE_FILE}"]
    if pack.browser_requirements is not None:
        found = next((i for i, v in enumerate(settings) if v.startswith("PYTHONPATH=")), None)
        if found is None:
            out.append(f"PYTHONPATH={DRIVER_DIR}")
        else:
            settings[found] = f"PYTHONPATH={DRIVER_DIR}:" + settings[found][len("PYTHONPATH=") :]
        out.append(f"PLAYWRIGHT_NODEJS_PATH={TOOLS_NODE}")
    return ("env", *out, *settings, *command)


__all__ = [
    "AXE_ENV",
    "BROWSER_DIR",
    "BROWSER_ENV",
    "DESKTOP_DIR",
    "DESKTOP_ENV",
    "DRIVER_DIR",
    "LAUNCHER",
    "BrowserKit",
    "DebPackage",
    "browser_kit",
    "default_cache_dir",
    "deliver_browser",
    "deliver_desktop",
    "desktop_kit",
    "fetch_browser",
    "install_browser",
    "parse_browser_lock",
    "with_browser",
]
