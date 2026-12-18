"""Keeps the result of a search for a short time, so that a repeated question does not run the retrieval again.

Only passages of the corpus are kept, under a hash of the request. Neither the question nor anything about the person
who asked is stored, and the key names the index and the settings, so another index never answers from these entries.
"""

from collections.abc import Callable
import json
from math import ceil
from random import Random
from threading import Event, Lock
from time import monotonic, sleep
from typing import Any

from App.modules.rag.application.ports import Cache
from App.modules.rag.application.tracing import event
from App.modules.rag.domain.fingerprint import fingerprint


# Raise the number when the stored form changes. Older entries are then never read again and expire.
NAMESPACE = "rag:search:1:"
POLL_SECONDS = 0.05
random = Random()


def ignore(outcome: str) -> None:
    """Used when nobody counts the outcomes."""


def some_seconds(ttl_seconds: int) -> int:
    """Up to a tenth more, so that entries stored at the same moment do not all expire at the same moment."""
    return random.randint(0, ttl_seconds // 10)


def dump(result: dict) -> bytes | None:
    """The stored form, or None for a result that would not come back exactly as it is."""
    try:
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        return payload if json.loads(payload) == result else None
    except (TypeError, ValueError):
        return None


def load(payload: bytes | None) -> dict | None:
    try:
        result = json.loads(payload) if payload else None
    except ValueError:
        return None
    return result if isinstance(result, dict) and isinstance(result.get("hits"), list) else None


class Flight:
    """A search that runs in this process, for the other requests that ask the same in the meantime."""

    def __init__(self):
        self.done = Event()
        self.payload: bytes | None = None


class SearchCache:
    """Without a cache, and whenever the cache fails, every search simply runs.

    Of several identical requests that arrive together only one searches. The others take its result: in the same
    process directly, in other processes from the cache. None of them waits longer than wait_seconds.
    """

    def __init__(self, cache: Callable[[], Cache | None], *, ttl_seconds: int, wait_seconds: float, release: str = "",
                 count: Callable[[str], None] = ignore, extra_seconds: Callable[[int], int] = some_seconds):
        self.cache = cache
        self.ttl_seconds = ttl_seconds
        self.wait_seconds = wait_seconds
        self.release = release
        self.count = count
        self.extra_seconds = extra_seconds
        self.lock = Lock()
        self.flights: dict[str, Flight] = {}

    def fetch(self, version: Callable[[], str], request: Any, search: Callable[[], dict]) -> dict:
        """The result of search() for this request, from the cache when it is there.

        version() names the index and the retrieval settings in use. A failed search is never stored.
        """
        cache = self.cache()
        if cache is None or self.ttl_seconds < 1:
            return search()
        try:
            key = NAMESPACE + fingerprint([self.release, version(), request])
        except Exception:
            return self._finish("uncacheable", search())
        if (found := load(cache.get(key))) is not None:
            return self._finish("hit", found)

        with self.lock:
            running = self.flights.get(key)
            flight = running or self.flights.setdefault(key, Flight())
        if running:
            running.done.wait(self.wait_seconds)
            shared = load(running.payload)
            return self._finish("shared", shared) if shared is not None else self._finish("miss", search())

        claim, claimed = key + ":running", False
        try:
            claimed = cache.claim(claim, ttl_seconds=max(1, ceil(self.wait_seconds)))
            if not claimed and (found := self._wait(cache, key)) is not None:
                flight.payload = dump(found)
                return self._finish("shared", found)
            result = search()
            payload = dump(result)
            if payload is None:
                return self._finish("uncacheable", result)
            cache.set(key, payload, ttl_seconds=self.ttl_seconds + self.extra_seconds(self.ttl_seconds))
            flight.payload = payload
            return self._finish("miss", result)
        finally:
            if claimed:
                cache.release(claim)
            with self.lock:
                self.flights.pop(key, None)
            flight.done.set()

    def _wait(self, cache: Cache, key: str) -> dict | None:
        """Another process searches for the same. Its result is taken when it arrives in time."""
        deadline = monotonic() + self.wait_seconds
        while monotonic() < deadline:
            sleep(POLL_SECONDS)
            if (found := load(cache.get(key))) is not None:
                return found
        return None

    def _finish(self, outcome: str, result: dict) -> dict:
        self.count(outcome)
        event("search_cache", outcome=outcome)
        return result
