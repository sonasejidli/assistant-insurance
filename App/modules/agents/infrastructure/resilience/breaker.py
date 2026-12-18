"""A circuit breaker: stop calling a service that keeps failing, and try it again carefully after a pause."""

from collections.abc import Callable
import logging
from threading import Lock
from time import monotonic
from typing import Any

from App.modules.agents.application.ports import Unavailable


log = logging.getLogger(__name__)


class CircuitBreaker:
    """Closed: calls pass, and failures in a row are counted. Open: calls fail at once, without reaching the service.

    After the pause one call is let through as a test. Its success closes the circuit, and its failure opens it again
    for another pause. Only Unavailable counts as a failure. Any other answer shows that the service is there.
    """

    def __init__(self, service: str, threshold: Callable[[], int], pause: Callable[[], float],
                 clock: Callable[[], float] = monotonic):
        self.service = service
        self.threshold = threshold
        self.pause = pause
        self.clock = clock
        self.lock = Lock()
        self.failures = 0
        self.opened_at: float | None = None
        self.testing = False

    def retry_after(self) -> float:
        """Seconds until a call may be tried. Zero while the circuit is closed."""
        with self.lock:
            if self.opened_at is None:
                return 0
            remaining = self.opened_at + self.pause() - self.clock()
            # While the test call runs, others check back shortly instead of failing with it.
            return max(remaining, 1.0 if self.testing else 0.0)

    def call[T](self, function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        self._enter()
        try:
            result = function(*args, **kwargs)
        except Unavailable:
            self._failed()
            raise
        except Exception:
            self._answered()
            raise
        except BaseException:
            with self.lock:
                self.testing = False
            raise
        self._answered()
        return result

    def _enter(self) -> None:
        with self.lock:
            if self.opened_at is None:
                return
            remaining = self.opened_at + self.pause() - self.clock()
            if remaining > 0 or self.testing:
                # The caller is told how long to stay away, so it does not come back at once.
                raise Unavailable(self.service, max(remaining, self.pause() if self.testing else 0))
            self.testing = True

    def _failed(self) -> None:
        with self.lock:
            self.failures += 1
            if self.testing or self.failures >= self.threshold():
                if self.opened_at is None or self.testing:
                    log.warning("circuit_open service=%s failures=%d pause_seconds=%.0f", self.service, self.failures, self.pause())
                self.opened_at, self.testing = self.clock(), False

    def _answered(self) -> None:
        with self.lock:
            if self.opened_at is not None:
                log.warning("circuit_closed service=%s", self.service)
            self.failures, self.opened_at, self.testing = 0, None, False
