"""What a long-running process needs: a stop on request, a sign of life, and the loop of the relay."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
import logging
from pathlib import Path
import signal
from threading import Event
from time import monotonic, time

import anyio

from App.modules.agents.domain.retry import backoff


log = logging.getLogger(__name__)
RETRY_LIMIT_SECONDS = 30
BEAT_SECONDS = 5


def serve(run: Callable[[], None], stop: Callable[[], None],
          resources: Callable[[], AbstractAsyncContextManager[None]] | None = None) -> None:
    """Run until the process is asked to stop. SIGTERM, which Docker sends, and Ctrl+C let the running work finish."""
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop())
    if resources is None:
        run()
    else:
        anyio.run(_within, resources, run)


async def _within(resources: Callable[[], AbstractAsyncContextManager[None]], run: Callable[[], None]) -> None:
    """Keep the resources open while the work runs in a thread of its own."""
    async with resources():
        await anyio.to_thread.run_sync(run)


class Heartbeat:
    """A file that is touched while the process works. Its age tells a health check whether the process is stuck."""

    def __init__(self, path: Callable[[], Path]):
        self.path = path
        self.last = 0.0

    def beat(self) -> None:
        if monotonic() - self.last >= BEAT_SECONDS:
            self.path().touch()
            self.last = monotonic()

    def age(self) -> float | None:
        """Seconds since the last sign of life, or None if there never was one."""
        try:
            return max(0.0, time() - self.path().stat().st_mtime)
        except OSError:
            return None


class RelayLoop:
    """Calls the relay again and again. A database or broker that is away makes it wait longer, never stop."""

    def __init__(self, relay: Callable[[], int], *, poll: Callable[[], float], beat: Callable[[], None] = lambda: None,
                 report: Callable[[], None] = lambda: None, close: Callable[[], None] = lambda: None):
        self.relay = relay
        self.poll = poll
        self.beat = beat
        self.report = report
        self.close = close
        self.stopping = Event()

    def stop(self) -> None:
        self.stopping.set()

    def run(self) -> None:
        failures = 0
        try:
            while not self.stopping.is_set():
                try:
                    published = self.relay()
                    self.report()
                except Exception as exc:
                    failures += 1
                    wait = backoff(failures, limit=RETRY_LIMIT_SECONDS)
                    log.warning("The relay failed (%s), next attempt in %.0f s", type(exc).__name__, wait)
                    self.stopping.wait(wait)
                    continue
                failures = 0
                self.beat()
                if published == 0:
                    self.stopping.wait(self.poll())
        finally:
            self.close()
