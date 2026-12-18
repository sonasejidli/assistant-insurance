"""Redis implementation of the cache port. A failing server only means that nothing is cached."""

from collections.abc import Callable
import logging
from time import monotonic
from typing import TypeVar, cast

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from App.shared.infrastructure import telemetry


log = logging.getLogger(__name__)
# A reader waits for the cache, so it must never cost more than it saves.
TIMEOUT_SECONDS = 0.5
# After a failure the server is left alone for this long, so that a server that is away costs one wait and not one per
# request. The next call after the pause connects again by itself, also to a new server behind the same address.
PAUSE_SECONDS = 5.0
T = TypeVar("T")
FAILURES = telemetry.counter("cache.failures", "Calls that the cache server did not answer")


class RedisCache:
    def __init__(self, url: str):
        self.client = Redis.from_url(url, socket_connect_timeout=TIMEOUT_SECONDS, socket_timeout=TIMEOUT_SECONDS,
                                     retry=Retry(NoBackoff(), 0))
        self.paused_until = 0.0

    def get(self, key: str) -> bytes | None:
        # The client only returns text when it is told to decode replies.
        return self._ask("get", lambda: cast(bytes | None, self.client.get(key)), None)

    def set(self, key: str, value: bytes, *, ttl_seconds: int) -> None:
        self._ask("set", lambda: self.client.set(key, value, ex=ttl_seconds), None)

    def claim(self, key: str, *, ttl_seconds: int) -> bool:
        # Stored only if nobody holds it. It expires by itself, so a process that died does not block the others.
        return self._ask("claim", lambda: bool(self.client.set(key, b"1", nx=True, ex=ttl_seconds)), True)

    def release(self, key: str) -> None:
        self._ask("release", lambda: self.client.delete(key), None)

    def close(self) -> None:
        self.client.close()

    def _ask(self, operation: str, call: Callable[[], T], otherwise: T) -> T:
        if monotonic() < self.paused_until:
            return otherwise
        # The key is a hash and still stays out of the span, like every other value.
        with telemetry.span(f"cache {operation}", kind="client", attributes={"db.system.name": "redis"}) as current:
            try:
                return call()
            except (RedisError, OSError) as exc:
                self.paused_until = monotonic() + PAUSE_SECONDS
                telemetry.fail(current, type(exc).__name__)
                FAILURES.add(1)
                log.warning("Cache unavailable (%s)", type(exc).__name__, extra={"event": "cache_unavailable"})
                return otherwise


def open_cache(url: str) -> RedisCache | None:
    """Without a URL nothing is cached."""
    return RedisCache(url) if url else None
