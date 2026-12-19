"""Counts of the question answering module."""

from App.shared.infrastructure import telemetry


SEARCH_CACHE = telemetry.counter("search.cache.requests", "Searches by what the cache did: hit, shared, miss or uncacheable")


def count_search_cache(outcome: str) -> None:
    SEARCH_CACHE.add(1, {"outcome": outcome})
