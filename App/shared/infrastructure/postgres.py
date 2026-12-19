"""Connections to PostgreSQL for one process: pooled, with the primary for changes and an optional replica for reads.

Technical only. Which read may be a little old is decided by the module that asks for it.
"""

from collections import deque
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
import logging
from threading import Lock
from time import monotonic
from typing import Any, TypeVar
import weakref

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import ConnectionPool

from App.shared.infrastructure import telemetry


log = logging.getLogger(__name__)
CONNECT_TIMEOUT_SECONDS = 5
# How often the replica is compared with the primary. Between two comparisons the last answer is used.
CHECK_SECONDS = 1.0
# A comparison happens inside a request, so it may not wait long. After one that failed, the next comes later.
CHECK_TIMEOUT_SECONDS = 1.0
RETRY_SECONDS = 5.0
# After this long without success the pool stops its attempts, and the next request starts a new one at once.
# Longer, and a server that was away for minutes would be found again only at the next attempt, up to a minute later.
RECONNECT_SECONDS = 15.0
SAMPLES = 120
MAX_IDLE_SECONDS = 300
MAX_LIFETIME_SECONDS = 1800
T = TypeVar("T")
READS = telemetry.counter("db.reads", "Reads that may be a little old, by the server that answered")
STALENESS = telemetry.gauge("db.replica.staleness", "Seconds by which the read replica is behind", "s")
USABLE = telemetry.gauge("db.replica.usable", "1 while reads use the replica, 0 while they use the primary")


def none() -> str:
    return ""


def zero() -> int:
    return 0


def parameters(url: str, statement_timeout_ms: int = 0) -> dict[str, Any]:
    """Connection parameters. Options in the address, such as the schema, are kept."""
    values: dict[str, Any] = dict(conninfo_to_dict(url))
    if statement_timeout_ms:
        values["options"] = f"{values.get('options', '')} -c statement_timeout={statement_timeout_ms}".strip()
    values.setdefault("connect_timeout", CONNECT_TIMEOUT_SECONDS)
    return values


def position(lsn: str) -> int:
    """A position in the write-ahead log, such as 0/16B3748, as a number that can be compared."""
    high, _, low = lsn.partition("/")
    return (int(high, 16) << 32) + int(low, 16)


class Server:
    """Connections to one server. The pool opens at the first use, and a changed address or size opens a new one."""

    def __init__(self, url: Callable[[], str], size: Callable[[], int], statement_timeout_ms: Callable[[], int], name: str):
        self.url = url
        self.size = size
        self.statement_timeout_ms = statement_timeout_ms
        self.name = name
        self.lock = Lock()
        self.key: tuple[str, int, int] | None = None
        self.pool: ConnectionPool | None = None
        self.release: Callable[[], Any] | None = None

    @contextmanager
    def connection(self, timeout: float | None = None, *, traced: bool = True) -> Iterator[psycopg.Connection]:
        """One transaction: committed at the end of the block, rolled back by an exception."""
        if traced:
            with telemetry.span("postgres transaction", kind="client",
                                attributes={"db.system.name": "postgresql", "db.pool": self.name}):
                with self._connection(timeout) as db:
                    yield db
        else:
            with self._connection(timeout) as db:
                yield db

    @contextmanager
    def _connection(self, timeout: float | None) -> Iterator[psycopg.Connection]:
        url, size, limit = self.url(), self.size(), self.statement_timeout_ms()
        if size < 1:
            values = parameters(url, limit)
            if timeout is not None:
                values["connect_timeout"] = max(1, round(timeout))
            with psycopg.connect(**values) as db:
                yield db
            return
        with self._open(url, size, limit).connection(timeout=timeout) as db:
            yield db

    def _open(self, url: str, size: int, limit: int) -> ConnectionPool:
        with self.lock:
            if self.pool is None or self.key != (url, size, limit):
                self._close()
                # One connection stays open. Every connection is tested when it is handed out, so one that a
                # failover or a restart of the server broke is replaced instead of failing a request.
                pool: ConnectionPool = ConnectionPool(
                    kwargs=parameters(url, limit), min_size=1, max_size=size, open=False, timeout=CONNECT_TIMEOUT_SECONDS,
                    check=ConnectionPool.check_connection, max_idle=MAX_IDLE_SECONDS, max_lifetime=MAX_LIFETIME_SECONDS,
                    name=self.name, reconnect_timeout=RECONNECT_SECONDS, num_workers=2)
                pool.open(wait=False)
                self.pool, self.key = pool, (url, size, limit)
                # Also closes the pool when this object is dropped or the process ends.
                self.release = weakref.finalize(self, pool.close)
                return pool
            return self.pool

    def _close(self) -> None:
        if self.release:
            self.release()
        self.pool = self.release = self.key = None

    def close(self) -> None:
        with self.lock:
            self._close()


class Database:
    """The database of a module.

    transaction() always uses the primary. read() may use the replica and is only for data that may be a little old.
    """

    def __init__(self, primary: Callable[[], str], *, replica: Callable[[], str] = none, pool_size: Callable[[], int] = zero,
                 statement_timeout_ms: Callable[[], int] = zero, max_lag_seconds: Callable[[], float] = zero,
                 name: str = "postgres", clock: Callable[[], float] = monotonic):
        self.primary_url = primary
        self.replica_url = replica
        self.statement_timeout_ms = statement_timeout_ms
        self.max_lag_seconds = max_lag_seconds
        self.name = name
        self.primary = Server(primary, pool_size, statement_timeout_ms, name)
        self.replica = Server(replica, pool_size, statement_timeout_ms, f"{name}-replica")
        self.clock = clock
        self.lock = Lock()
        self.samples: deque[tuple[float, int]] = deque(maxlen=SAMPLES)
        self.checked: float | None = None
        self.usable = False
        # Seconds by which the replica is behind, as far as known. For the metrics.
        self.staleness: float | None = None
        self.replica_reads = 0
        self.primary_reads = 0

    def transaction(self) -> AbstractContextManager[psycopg.Connection]:
        """A transaction on the primary: for every change and for every read that must see the latest state."""
        return self.primary.connection()

    def dedicated(self, **options: Any) -> psycopg.Connection[Any]:
        """A connection to the primary outside the pool, which the caller closes.

        For work that keeps state on the connection itself, such as a lock that lasts as long as the connection.
        """
        return psycopg.connect(**parameters(self.primary_url(), self.statement_timeout_ms()), **options)

    def read(self, run: Callable[[psycopg.Connection], T]) -> T:
        """Run a read that tolerates data up to max_lag_seconds old.

        It runs on the replica while the replica is known to be that fresh. Without a replica, with a replica that is
        behind or unreachable, or when the read fails there, it runs on the primary.
        """
        if self.replica_usable():
            try:
                with self.replica.connection() as db:
                    result = run(db)
                self.replica_reads += 1
                READS.add(1, {"db.pool": self.name, "target": "replica"})
                return result
            # Also a query that the replica cancelled to apply changes, or a table that a migration has not brought yet.
            except psycopg.Error as exc:
                self._distrust(exc)
        with self.primary.connection() as db:
            result = run(db)
        self.primary_reads += 1
        READS.add(1, {"db.pool": self.name, "target": "primary"})
        return result

    def replica_usable(self) -> bool:
        if not self.replica_url():
            return False
        now = self.clock()
        with self.lock:
            if self.checked is not None and now - self.checked < CHECK_SECONDS:
                return self.usable
            self.checked = now  # the other threads keep the last answer while this one asks
        try:
            staleness = self._measure(now)
        except (psycopg.Error, ValueError, TypeError) as exc:
            self._distrust(exc)
            return False
        usable = staleness is not None and staleness <= self.max_lag_seconds()
        with self.lock:
            if usable and not self.usable:
                log.info("Reads use the replica", extra={"event": "replica_state"})
            if self.usable and not usable:
                log.warning("Reads leave the replica (behind by more than the limit)", extra={"event": "replica_state"})
            self.usable, self.staleness = usable, staleness
        USABLE.set(int(usable), {"db.pool": self.name})
        if staleness is not None:
            STALENESS.set(staleness, {"db.pool": self.name})
        return usable

    def _measure(self, now: float) -> float | None:
        """Seconds by which the replica is behind, or None while that is not known yet.

        The position of the primary is noted at every check. The replica is as old as the newest noted position
        that it has reached. A replica that lost its primary reaches no new position, so its age keeps growing.
        """
        with self.primary.connection(timeout=CHECK_TIMEOUT_SECONDS, traced=False) as db:
            row = db.execute("SELECT pg_current_wal_lsn()::text").fetchone()
        head = position(row[0]) if row else 0
        with self.replica.connection(timeout=CHECK_TIMEOUT_SECONDS, traced=False) as db:
            state = db.execute("SELECT pg_is_in_recovery(), pg_last_wal_replay_lsn()::text").fetchone()
        with self.lock:
            self.samples.append((now, head))
            samples = list(self.samples)
        if not state or not state[0]:
            return 0.0  # the address leads to a server that takes changes itself, such as a promoted replica
        reached = [at for at, lsn in samples if lsn <= position(state[1])]
        return now - max(reached) if reached else None

    def _distrust(self, exc: Exception) -> None:
        with self.lock:
            if self.usable or self.staleness is not None:
                log.warning("Reads leave the replica (%s)", type(exc).__name__, extra={"event": "replica_state"})
            # The next comparison waits, so that a replica that is away does not slow a request down every second.
            self.usable, self.staleness, self.checked = False, None, self.clock() + RETRY_SECONDS - CHECK_SECONDS
        USABLE.set(0, {"db.pool": self.name})

    def ready(self, timeout: float = 2.0) -> bool:
        """Whether the primary answers. Never raises."""
        try:
            with self.primary.connection(timeout=timeout, traced=False) as db:
                db.execute("SELECT 1")
            return True
        except Exception as exc:
            log.warning("The database does not answer (%s)", type(exc).__name__, extra={"event": "database_unavailable"})
            return False

    def close(self) -> None:
        self.primary.close()
        self.replica.close()
