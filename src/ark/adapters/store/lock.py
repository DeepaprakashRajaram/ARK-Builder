"""Only one ARK process may open the store at a time.

An operating-system lock on a file next to the database, held for as long as
the store is open. The OS releases it when the process ends, even in a crash,
so there is never a stale lock to clean up. On Windows that release happens
asynchronously after a crash, so `acquire` retries for a short while before
reporting that another process holds the store.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


class StoreLocked(RuntimeError):
    """Another ARK process has the store open."""


class ProcessLock:
    def __init__(self, path: Path, wait_s: float = 5.0) -> None:
        self._path = path
        self._wait_s = wait_s
        self._fd: int | None = None

    def acquire(self) -> None:
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self._wait_s
        delay = 0.05
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    _lock(fd)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(delay)
                    delay = min(delay * 2, 0.5)
        except OSError:
            os.close(fd)
            raise StoreLocked(
                f"another ARK process is using this store (lock: {self._path.name})"
            ) from None
        except BaseException:
            os.close(fd)  # e.g. Ctrl+C during the wait: do not leak the handle (S1.2 review)
            raise
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            os.lseek(self._fd, 0, os.SEEK_SET)
            _unlock(self._fd)
        finally:
            os.close(self._fd)
            self._fd = None


if sys.platform == "win32":
    import msvcrt

    def _lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)
