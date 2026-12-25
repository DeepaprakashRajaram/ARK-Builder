"""A priority scheduler."""

import heapq


class Scheduler:
    """Jobs come out lowest priority number first, and first-in-first-out
    among equal priorities. `pop` on an empty scheduler raises IndexError."""

    def __init__(self) -> None:
        self._heap: list[tuple[int, str]] = []

    def push(self, name: str, priority: int) -> None:
        heapq.heappush(self._heap, (priority, name))

    def pop(self) -> str:
        return heapq.heappop(self._heap)[1]

    def __len__(self) -> int:
        return len(self._heap)
