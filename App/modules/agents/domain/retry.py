"""When failed work is tried again."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    """The waits between the attempts to handle an event. Three waits allow four attempts."""

    delays: tuple[float, ...] = (10, 60, 300)  # seconds
    jitter: float = 0.2  # each wait varies by this share, so that failed events do not all return at once

    @property
    def max_attempts(self) -> int:
        return len(self.delays) + 1

    def last(self, attempt: int) -> bool:
        return attempt >= self.max_attempts

    def delay(self, attempt: int, spread: float, at_least: float = 0) -> float:
        """Seconds to wait after this failed attempt. spread is a random number from 0 to 1."""
        base = self.delays[min(max(attempt, 1), len(self.delays)) - 1]
        return max(at_least, base * (1 + self.jitter * (2 * spread - 1)))


def backoff(failures: int, *, first: float = 1, limit: float = 60) -> float:
    """Seconds to wait after this many failures in a row. The wait doubles up to the limit."""
    return min(limit, first * 2 ** min(max(failures, 1) - 1, 20))
