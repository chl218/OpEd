"""How far a job over several files is, and how long the rest will take."""
from __future__ import annotations

import math
import time
from collections import deque

RECENT = 30.0  # s; the pace is taken from the last while, as files differ in how fast they go
MIN_ELAPSED, MIN_FRACTION = 3.0, 0.01  # before that an estimate would be a guess


class Progress:
    """``work`` gives each file's name, in the order they are done, and how long it takes
    compared with the others. Times are ``time.monotonic()`` seconds."""

    def __init__(self, work: dict[str, float], now: float | None = None):
        self._work = work
        self._names = list(work)
        self._sum = sum(work.values())
        self._begun = time.monotonic() if now is None else now
        self.fraction = 0.0
        self._recent: deque[tuple[float, float]] = deque([(self._begun, 0.0)])

    @property
    def total(self) -> int:
        return len(self._names)

    def position(self, name: str) -> int:
        """1 for the first file; 0 if the name is not known."""
        return self._names.index(name) + 1 if name in self._work else 0

    def update(self, name: str, frac: float, now: float | None = None) -> None:
        if name not in self._work or self._sum <= 0:
            return
        now = time.monotonic() if now is None else now
        before = sum(self._work[n] for n in self._names[:self._names.index(name)])
        self.fraction = min(1.0, (before + self._work[name] * frac) / self._sum)
        self._recent.append((now, self.fraction))
        while len(self._recent) > 2 and self._recent[1][0] <= now - RECENT:
            self._recent.popleft()

    def time_left(self, now: float | None = None) -> float | None:
        """Seconds, or None while there is too little to go by."""
        now = time.monotonic() if now is None else now
        (t0, f0), (t1, f1) = self._recent[0], self._recent[-1]
        if t1 - self._begun < MIN_ELAPSED or f1 < MIN_FRACTION or t1 <= t0 or f1 <= f0:
            return None
        return max(0.0, (1 - f1) * (t1 - t0) / (f1 - f0) - (now - t1))


def time_left_text(seconds: float | None) -> str:
    if seconds is None:
        return "Estimating time left…"
    if seconds < 10:
        return "Less than 10 s left"
    if seconds <= 50:
        return f"About {math.ceil(seconds / 10) * 10} s left"
    hours, minutes = divmod(math.ceil(seconds / 60), 60)
    parts = ([f"{hours} h"] if hours else []) + ([f"{minutes} min"] if minutes else [])
    return f"About {' '.join(parts)} left"
