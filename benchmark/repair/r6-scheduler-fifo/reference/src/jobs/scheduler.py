"""A priority scheduler."""

import heapq
import itertools


class Scheduler:
    """Jobs come out lowest priority number first, and first-in-first-out
    among equal priorities. `pop` on an empty scheduler raises IndexError."""

    def __init__(self) -> None:
        self._heap: list[tuple[int, int, str]] = []
        self._counter = itertools.count()

    def push(self, name: str, priority: int) -> None:
        heapq.heappush(self._heap, (priority, next(self._counter), name))

    def pop(self) -> str:
        if not self._heap:
            raise IndexError("pop from an empty scheduler")
        return heapq.heappop(self._heap)[2]

    def __len__(self) -> int:
        return len(self._heap)
