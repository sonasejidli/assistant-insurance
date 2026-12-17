"""Redis implementation of the cache port. A failing server only means that nothing is cached."""

import logging
from typing import cast

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry


log = logging.getLogger(__name__)
# A reader waits for the cache, so it must never cost more than it saves.
TIMEOUT_SECONDS = 0.5


class RedisCache:
    def __init__(self, url: str):
        self.client = Redis.from_url(url, socket_connect_timeout=TIMEOUT_SECONDS, socket_timeout=TIMEOUT_SECONDS,
                                     retry=Retry(NoBackoff(), 0))

    def get(self, key: str) -> bytes | None:
        try:
            # The client only returns text when it is told to decode replies.
            return cast(bytes | None, self.client.get(key))
        except (RedisError, OSError) as exc:
            self._unavailable(exc)
            return None

    def set(self, key: str, value: bytes, *, ttl_seconds: int) -> None:
        try:
            self.client.set(key, value, ex=ttl_seconds)
        except (RedisError, OSError) as exc:
            self._unavailable(exc)

    def close(self) -> None:
        self.client.close()

    @staticmethod
    def _unavailable(exc: Exception) -> None:
        log.warning("Cache unavailable (%s)", type(exc).__name__, extra={"event": "cache_unavailable"})


def open_cache(url: str) -> RedisCache | None:
    """Without a URL nothing is cached."""
    return RedisCache(url) if url else None
