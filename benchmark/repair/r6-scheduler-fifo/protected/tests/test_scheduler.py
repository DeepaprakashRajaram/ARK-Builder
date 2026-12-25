import pytest

from jobs.scheduler import Scheduler


def test_lower_number_first() -> None:
    s = Scheduler()
    s.push("low", 5)
    s.push("high", 1)
    assert [s.pop(), s.pop()] == ["high", "low"]


def test_equal_priorities_are_fifo() -> None:
    s = Scheduler()
    for name in ("zeta", "alpha", "mid"):
        s.push(name, 2)
    assert [s.pop(), s.pop(), s.pop()] == ["zeta", "alpha", "mid"]


def test_interleaved_push_and_pop() -> None:
    s = Scheduler()
    s.push("b", 1)
    s.push("a", 1)
    assert s.pop() == "b"
    s.push("c", 0)
    s.push("aa", 1)
    assert [s.pop(), s.pop(), s.pop()] == ["c", "a", "aa"]


def test_empty_pop_raises() -> None:
    with pytest.raises(IndexError):
        Scheduler().pop()


def test_len_counts_waiting_jobs() -> None:
    s = Scheduler()
    s.push("x", 1)
    s.push("y", 1)
    s.pop()
    assert len(s) == 1
