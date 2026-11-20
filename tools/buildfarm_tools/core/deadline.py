"""Virtualizable clock protocol and monotonic deadline context."""

import time
from dataclasses import dataclass, field
from typing import Protocol, Self, runtime_checkable

from buildfarm_tools.core.errors import DeadlineExceededError


@runtime_checkable
class Clock(Protocol):
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError(f"sleep seconds must be non-negative, got {seconds}")
        if seconds > 0:
            time.sleep(seconds)


@dataclass(frozen=True)
class DeadlineContext:
    deadline_monotonic: float
    clock: Clock = field(default_factory=SystemClock)

    @classmethod
    def from_timeout(cls, timeout_seconds: float, clock: Clock | None = None) -> Self:
        if timeout_seconds < 0:
            raise ValueError(f"timeout_seconds must be non-negative, got {timeout_seconds}")
        c = clock if clock is not None else SystemClock()
        return cls(deadline_monotonic=c.monotonic() + timeout_seconds, clock=c)

    def remaining_seconds(self) -> float:
        remaining = self.deadline_monotonic - self.clock.monotonic()
        if remaining <= 0:
            raise DeadlineExceededError("Operation exceeded its deadline budget")
        return remaining

    def remaining_int_seconds(self, minimum: int = 1) -> int:
        if minimum < 1:
            raise ValueError(f"minimum must be >= 1, got {minimum}")
        return max(minimum, int(self.remaining_seconds()))

    def check(self) -> None:
        self.remaining_seconds()

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError(f"sleep seconds must be non-negative, got {seconds}")
        remaining = self.remaining_seconds()
        if seconds > 0:
            self.clock.sleep(min(seconds, remaining))
