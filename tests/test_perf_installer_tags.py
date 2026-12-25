"""ARK's wheel installer skips wheels built for another Python, whatever their order."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

from ark.verify.wheelhouse import _INSTALLER  # pyright: ignore[reportPrivateUsage]


def test_a_wheel_for_another_python_is_never_installed(tmp_path: Path) -> None:
    wheels = tmp_path / "w"
    wheels.mkdir()
    hashes: list[str] = []
    # `py2` sorts after `cp3..`: an installer that ignores tags would take it last.
    for name, body in (
        (f"fast-1.0-cp{sys.version_info[0]}{sys.version_info[1]}-none-any.whl", b"mine"),
        ("fast-1.0-py2-none-any.whl", b"python 2"),
    ):
        with zipfile.ZipFile(wheels / name, "w") as zf:
            zf.writestr("fast/__init__.py", body)
        hashes.append(hashlib.sha256((wheels / name).read_bytes()).hexdigest())
    (tmp_path / "req.txt").write_text(
        "fast==1.0 " + " ".join(f"--hash=sha256:{h}" for h in hashes) + "\n", encoding="utf-8"
    )
    (tmp_path / "install.py").write_text(_INSTALLER, encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-I", str(tmp_path / "install.py"), str(tmp_path / "req.txt"),
         str(wheels), str(tmp_path / "t")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "t" / "fast" / "__init__.py").read_bytes() == b"mine"
