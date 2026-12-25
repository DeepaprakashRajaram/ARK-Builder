"""B12: every download ARK makes on the host has a size limit."""

from __future__ import annotations

import pytest

from ark.verify.pack import PackError
from ark.verify.wheelhouse import read_capped


class Chunks:
    """An HTTP answer read in pieces: full chunks, then a short one at the end."""

    def __init__(self, *parts: bytes) -> None:
        self.parts = list(parts)
        self.reads = 0

    def read(self, n: int = -1) -> bytes:
        del n
        self.reads += 1
        return self.parts.pop(0) if self.parts else b""

    def __enter__(self) -> Chunks:
        return self

    def __exit__(self, *args: object) -> None:
        return None


MIB = 1024 * 1024


def test_a_download_is_read_whole_up_to_its_limit() -> None:
    resp = Chunks(b"a" * MIB, b"b" * MIB, b"end")
    assert read_capped(resp, 3 * MIB, "x") == b"a" * MIB + b"b" * MIB + b"end"
    assert read_capped(Chunks(b"exact"), 5, "x") == b"exact"


def test_more_than_the_limit_is_refused_before_it_is_all_read() -> None:
    resp = Chunks(b"a" * MIB, b"b" * MIB, b"c" * MIB, b"never read")
    with pytest.raises(PackError, match="larger than"):
        read_capped(resp, 2 * MIB, "the archive")
    assert resp.reads == 3  # it stopped at the chunk that went over
