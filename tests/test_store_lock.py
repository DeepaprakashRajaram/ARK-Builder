"""Only one ARK process may open the store; a crashed holder leaves no stale lock."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ark.adapters.store import SqliteStore, StoreLocked

SRC = Path(__file__).resolve().parents[1] / "src"

HOLDER = r"""
import sys
from pathlib import Path
from ark.adapters.store import SqliteStore
store = SqliteStore.open(Path(sys.argv[1]))
print("holding", flush=True)
sys.stdin.read()  # hold the lock until the parent kills us or closes stdin
"""


def test_second_open_in_the_same_process_is_refused(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db"):
        with pytest.raises(StoreLocked):
            SqliteStore.open(tmp_path / "ark.db", lock_wait_s=0.2)
    with SqliteStore.open(tmp_path / "ark.db"):
        pass


def test_other_process_is_refused_until_the_holder_dies(tmp_path: Path) -> None:
    db = tmp_path / "ark.db"
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(db)],
        env={**os.environ, "PYTHONPATH": str(SRC)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "holding"
        with pytest.raises(StoreLocked):
            SqliteStore.open(db, lock_wait_s=0.2)
        holder.kill()  # a crash: no clean release
        holder.wait(timeout=30)
        # Windows releases a dead process's lock asynchronously; the default wait covers it.
        with SqliteStore.open(db):
            pass
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=30)


def test_interrupted_wait_does_not_leak_the_file_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl+C during the retry wait closes the handle it opened (S1.2 review, finding 3)."""
    from ark.adapters.store import lock as lock_module

    opened: list[int] = []
    real_open = os.open

    def spy_open(*args: Any, **kwargs: Any) -> int:
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    with SqliteStore.open(tmp_path / "ark.db"):
        monkeypatch.setattr(lock_module.os, "open", spy_open)
        monkeypatch.setattr(lock_module.time, "sleep", interrupt)
        with pytest.raises(KeyboardInterrupt):
            lock_module.ProcessLock(tmp_path / "ark.db.lock", wait_s=5).acquire()
        monkeypatch.undo()
        assert opened, "the lock never opened its file"
        with pytest.raises(OSError):
            os.fstat(opened[-1])
