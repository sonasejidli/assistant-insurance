"""Run analyses in worker threads while the application is open."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging


log = logging.getLogger(__name__)


class ThreadRunner:
    def __init__(self, workers: Callable[[], int]):
        self.workers = workers
        self.executor: ThreadPoolExecutor | None = None

    def __call__(self, job: Callable[[], None]) -> None:
        if self.executor is None:
            raise RuntimeError("The runner is not open")
        self.executor.submit(self._run, job)

    @contextmanager
    def open(self) -> Iterator[None]:
        self.executor = ThreadPoolExecutor(self.workers(), thread_name_prefix="agents")
        try:
            yield
        finally:
            # Waiting jobs are dropped here and continue at the next start.
            self.executor.shutdown(wait=True, cancel_futures=True)
            self.executor = None

    @staticmethod
    def _run(job: Callable[[], None]) -> None:
        try:
            job()
        except Exception as exc:
            log.error("A background job of the agents failed (%s)", type(exc).__name__)
