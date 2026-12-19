"""Search results are reused for identical requests only, and a cache that fails changes nothing."""

from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier, Event, Lock
import time
import unittest
from unittest.mock import Mock
from uuid import uuid4

from App.modules.rag.application.options import AnswerOptions
from App.modules.rag.application.services.query_planning import QueryPlanner
from App.modules.rag.application.services.search_cache import NAMESPACE, SearchCache
from App.modules.rag.application.tracing import RequestTracer
from App.modules.rag.application.use_cases.search_documents import SearchCommand, SearchDocuments
from App.modules.rag.infrastructure.cache.redis_cache import PAUSE_SECONDS, RedisCache
from App.shared.application.errors import ServiceUnavailable
from tests.integration import integration
from tests.support import TEMPLATES, TERMINOLOGY


QUESTION = "Sığorta hadisəsi baş verdikdə nə etməli?"
PRIVATE = "Mənim maaşım 1000 manatdır, sığorta haqqı nə qədər olacaq?"


class MemoryCache:
    """What Redis does, in a dictionary. Several of these over the same dictionary stand for several processes."""

    def __init__(self, values=None):
        self.values = {} if values is None else values
        self.ttl = {}
        self.lock = Lock()

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, *, ttl_seconds):
        self.values[key], self.ttl[key] = value, ttl_seconds

    def claim(self, key, *, ttl_seconds):
        with self.lock:
            if key in self.values:
                return False
            self.values[key], self.ttl[key] = b"1", ttl_seconds
            return True

    def release(self, key):
        self.values.pop(key, None)

    def entries(self):
        return {key: value for key, value in self.values.items() if not key.endswith(":running")}


class Retriever:
    """Finds one passage and counts how often it was asked."""

    def __init__(self, version="index-1", delay=0.0):
        self.version, self.delay, self.calls, self.error = version, delay, 0, None
        self.lock = Lock()

    def search(self, question, k=5, filters=None, article=None):
        with self.lock:
            self.calls += 1
            number = self.calls
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return [{"doc": "law.pdf", "article": article, "text": f"Maddə {k}", "found_by_search": number}], 0.75


class CacheCase(unittest.TestCase):
    def setUp(self):
        self.cache, self.retriever, self.outcomes = MemoryCache(), Retriever(), []

    def use_case(self, cache=None, *, retriever=None, release="build-1", ttl=300, wait=5.0, options=None):
        cache = self.cache if cache is None else cache
        options = options or AnswerOptions()
        search_cache = SearchCache(lambda: cache or None, ttl_seconds=ttl, wait_seconds=wait, release=release,
                                   count=self.outcomes.append, extra_seconds=lambda _: 0)
        return SearchDocuments(QueryPlanner(Mock(), options, TERMINOLOGY), RequestTracer(options, Mock(), Mock(return_value=("unavailable", 503))),
                               lambda: retriever or self.retriever, TEMPLATES, search_cache)

    def search(self, question=QUESTION, limit=5, *, use_case=None, **changes):
        return (use_case or self.use_case())(SearchCommand(question, limit, **changes))


class ReuseTests(CacheCase):
    def test_a_repeated_question_is_searched_once_and_answered_identically(self):
        first = self.search()
        self.assertEqual(self.search(), first)
        self.assertEqual((self.retriever.calls, self.outcomes), (1, ["miss", "hit"]))
        self.assertEqual(first, {"hits": [{"doc": "law.pdf", "article": None, "text": "Maddə 5", "found_by_search": 1}],
                                 "match_type": "hybrid", "score": 0.75})

    def test_every_part_of_the_request_belongs_to_the_key(self):
        self.search()
        for changes in ({"question": QUESTION + " Bakıda"}, {"limit": 6}, {"filters": {"doc": "law.pdf"}}, {"article": "12"},
                        {"language": "en"}, {"standalone": True}, {"history": ["Əvvəlki sual nə idi?"]}):
            with self.subTest(changes=changes):
                before = self.retriever.calls
                self.search(**changes)
                self.assertEqual(self.retriever.calls, before + 1)
        self.assertEqual(len(self.cache.entries()), 8)

    def test_another_index_another_build_and_other_settings_never_answer_from_these_entries(self):
        self.search()
        self.search(use_case=self.use_case(retriever=Retriever("index-2")))
        self.search(use_case=self.use_case(release="build-2"))
        planned = self.use_case(options=AnswerOptions(query_routing=True))
        planned.planner.plan_query = Mock(return_value=None)
        self.search(use_case=planned)
        self.assertEqual(len(self.cache.entries()), 4)
        # And the first one is still answered from its own entry.
        self.search()
        self.assertEqual(self.retriever.calls, 3)

    def test_entries_expire_and_carry_a_namespace_with_a_version(self):
        self.search(use_case=self.use_case(ttl=120))
        (key, ttl), = ((key, self.cache.ttl[key]) for key in self.cache.entries())
        self.assertRegex(key, "^" + NAMESPACE + "[0-9a-f]{64}$")
        self.assertEqual((NAMESPACE, ttl), ("rag:search:1:", 120))

    def test_entries_do_not_all_expire_at_the_same_moment(self):
        cache = SearchCache(lambda: self.cache, ttl_seconds=300, wait_seconds=1)
        for number in range(40):
            cache.fetch(lambda: "index-1", number, lambda: {"hits": []})
        lifetimes = {self.cache.ttl[key] for key in self.cache.entries()}
        self.assertGreater(len(lifetimes), 1)
        self.assertTrue(all(300 <= seconds <= 330 for seconds in lifetimes))

    def test_neither_the_question_nor_the_person_is_stored(self):
        self.search(PRIVATE, history=["Mən Bakıda yaşayıram"])
        stored = " ".join(key + value.decode() for key, value in self.cache.values.items())
        for private in ("maaş", "1000", "Bakıda"):
            self.assertNotIn(private, stored)

    def test_a_stored_result_is_a_copy_that_a_caller_may_change(self):
        self.search()["hits"].clear()
        self.assertEqual(len(self.search()["hits"]), 1)

    def test_a_question_that_needs_its_topic_first_is_not_stored(self):
        self.assertEqual(self.search("Hansı sənədlər tələb olunur?")["match_type"], "clarification")
        self.assertEqual((self.cache.values, self.outcomes), ({}, []))

    def test_a_failed_search_is_not_stored_and_the_next_one_searches_again(self):
        self.retriever.error = RuntimeError("index away")
        with self.assertRaises(ServiceUnavailable):
            self.search()
        self.assertEqual(self.cache.values, {})  # nothing stored, and the mark that a search runs is gone
        self.retriever.error = None
        self.assertEqual(len(self.search()["hits"]), 1)

    def test_a_result_that_would_not_come_back_exactly_is_not_stored(self):
        for hits in ([{"pages": (1, 2)}], [{"score": float("nan")}], [{"found": object()}], [{1: "page"}]):
            with self.subTest(hits=hits):
                self.retriever.search = Mock(return_value=(hits, 0.5))
                self.assertIs(self.search()["hits"], hits)
                self.assertEqual(self.cache.values, {})
        self.assertEqual(set(self.outcomes), {"uncacheable"})

    def test_damaged_entries_are_replaced(self):
        first = self.search()
        key, = self.cache.entries()
        for damaged in (b"not json", b"[]", b'{"hits": 1}', b"\xff", b""):
            with self.subTest(damaged=damaged):
                self.cache.values[key] = damaged
                self.assertEqual(self.search()["hits"][0]["text"], first["hits"][0]["text"])
                self.assertIn(b'"hits":[{', self.cache.values[key])

    def test_a_retriever_without_a_version_is_searched_every_time(self):
        retriever = Mock(spec=["search"])
        retriever.search.return_value = [{"text": "Maddə"}], 1.0
        use_case = self.use_case(retriever=retriever)
        self.search(use_case=use_case)
        self.search(use_case=use_case)
        self.assertEqual((retriever.search.call_count, self.cache.values), (2, {}))


class SwitchedOffTests(CacheCase):
    def test_without_a_cache_every_search_runs_and_nothing_is_counted(self):
        use_case = self.use_case(cache=False)
        self.search(use_case=use_case)
        self.search(use_case=use_case)
        self.assertEqual((self.retriever.calls, self.outcomes), (2, []))

    def test_a_lifetime_of_zero_switches_it_off(self):
        use_case = self.use_case(ttl=0)
        self.search(use_case=use_case)
        self.search(use_case=use_case)
        self.assertEqual((self.retriever.calls, self.cache.values), (2, {}))

    def test_a_use_case_built_without_one_works_as_before(self):
        options = AnswerOptions()
        use_case = SearchDocuments(QueryPlanner(Mock(), options, TERMINOLOGY), RequestTracer(options, Mock(), Mock(return_value=("unavailable", 503))),
                                   lambda: self.retriever, TEMPLATES)
        self.assertEqual(len(use_case(SearchCommand(QUESTION, 5))["hits"]), 1)


class ManyAtOnceTests(CacheCase):
    """An entry that expired while many ask for it must not start as many searches."""

    def together(self, use_cases, count):
        barrier = Barrier(count)

        def ask(number):
            barrier.wait(10)
            return self.search(use_case=use_cases[number % len(use_cases)])
        with ThreadPoolExecutor(count) as pool:
            return list(pool.map(ask, range(count)))

    def test_identical_requests_in_one_process_search_once(self):
        self.retriever.delay = 0.3
        results = self.together([self.use_case()], 12)
        self.assertEqual(self.retriever.calls, 1)
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(len({id(result) for result in results}), 12)  # each request has its own copy
        self.assertEqual(sorted(set(self.outcomes)), ["miss", "shared"])

    def test_identical_requests_in_several_processes_search_once(self):
        self.retriever.delay = 0.3
        processes = [self.use_case(MemoryCache(self.cache.values)) for _ in range(3)]
        results = self.together(processes, 9)
        self.assertEqual(self.retriever.calls, 1)
        self.assertTrue(all(result == results[0] for result in results))

    def test_different_requests_do_not_wait_for_each_other(self):
        self.retriever.delay = 0.3
        use_case, barrier = self.use_case(), Barrier(4)

        def ask(number):
            barrier.wait(10)
            return self.search(limit=number + 1, use_case=use_case)
        started = time.monotonic()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(ask, range(4)))
        self.assertEqual(self.retriever.calls, 4)
        self.assertLess(time.monotonic() - started, 0.9)

    def test_nobody_waits_longer_than_allowed_for_a_search_that_hangs(self):
        release, first_started = Event(), Event()
        original = self.retriever.search

        def hanging(*args, **kwargs):
            if not first_started.is_set():
                first_started.set()
                release.wait(20)
            return original(*args, **kwargs)
        self.retriever.search = hanging
        use_case = self.use_case(wait=0.3)
        with ThreadPoolExecutor(2) as pool:
            slow = pool.submit(self.search, use_case=use_case)
            first_started.wait(10)
            started = time.monotonic()
            self.assertEqual(len(self.search(use_case=use_case)["hits"]), 1)  # searched itself
            self.assertLess(time.monotonic() - started, 2)
            release.set()
            self.assertEqual(len(slow.result(10)["hits"]), 1)

    def test_when_the_search_of_another_process_fails_the_waiting_one_searches_itself(self):
        other = MemoryCache(self.cache.values)
        key = next(iter(self.keys_of(lambda: self.search())))
        self.cache.values.clear()
        other.claim(key + ":running", ttl_seconds=5)  # a process that started and never finished
        started = time.monotonic()
        self.assertEqual(len(self.search(use_case=self.use_case(wait=0.3))["hits"]), 1)
        self.assertLess(time.monotonic() - started, 2)
        # The mark of the other process is not removed by this one.
        self.assertIn(key + ":running", self.cache.values)

    def keys_of(self, action):
        action()
        return list(self.cache.entries())

    def test_a_failed_search_fails_only_the_requests_that_ran_it(self):
        self.retriever.delay, self.retriever.error = 0.2, RuntimeError("index away")
        use_case, barrier = self.use_case(), Barrier(4)

        def ask(_):
            barrier.wait(10)
            try:
                return self.search(use_case=use_case)
            except ServiceUnavailable:
                return None
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(ask, range(4)))
        self.assertEqual((results, self.cache.values), ([None] * 4, {}))
        self.retriever.error = None
        self.assertEqual(len(self.search(use_case=use_case)["hits"]), 1)


class UnreachableServerTests(CacheCase):
    def test_search_works_and_asks_the_server_once_not_at_every_step(self):
        cache = RedisCache("redis://:hidden-password@127.0.0.1:1/0")
        self.addCleanup(cache.close)
        use_case = self.use_case(cache)
        with self.assertLogs("App.modules.rag.infrastructure.cache.redis_cache", "WARNING") as logs:
            first = self.search(use_case=use_case)
            self.assertEqual(self.search(use_case=use_case)["hits"][0]["text"], first["hits"][0]["text"])
        self.assertEqual((self.retriever.calls, self.outcomes, len(logs.output)), (2, ["miss", "miss"], 1))
        self.assertNotIn("hidden-password", "".join(logs.output))

    def test_the_server_is_asked_again_after_the_pause(self):
        cache = RedisCache("redis://127.0.0.1:1/0")
        self.addCleanup(cache.close)
        with self.assertLogs("App.modules.rag.infrastructure.cache.redis_cache", "WARNING") as logs:
            self.assertIsNone(cache.get("a"))
            self.assertTrue(cache.claim("a", ttl_seconds=1))  # the caller does the work itself
            cache.set("a", b"1", ttl_seconds=1)
            cache.release("a")
            self.assertEqual(len(logs.output), 1)
            self.assertGreater(cache.paused_until, time.monotonic() + PAUSE_SECONDS - 1)
            cache.paused_until = 0
            self.assertIsNone(cache.get("a"))
            self.assertEqual(len(logs.output), 2)


@integration("REDIS_TEST_URL")
class RedisSearchCacheTests(CacheCase):
    def setUp(self):
        super().setUp()
        self.redis = RedisCache(os.environ["REDIS_TEST_URL"])
        self.addCleanup(self.redis.close)
        self.release = f"test-{uuid4().hex}"

    def test_a_result_is_shared_between_processes_and_expires(self):
        first = self.search(use_case=self.use_case(self.redis, release=self.release, ttl=1))
        other = RedisCache(os.environ["REDIS_TEST_URL"])
        self.addCleanup(other.close)
        self.assertEqual(self.search(use_case=self.use_case(other, release=self.release, ttl=1)), first)
        self.assertEqual((self.retriever.calls, self.outcomes), (1, ["miss", "hit"]))
        time.sleep(1.3)
        self.search(use_case=self.use_case(other, release=self.release, ttl=1))
        self.assertEqual(self.retriever.calls, 2)

    def test_only_one_process_may_mark_a_search_as_running(self):
        key = f"test:{uuid4().hex}"
        other = RedisCache(os.environ["REDIS_TEST_URL"])
        self.addCleanup(other.close)
        self.assertTrue(self.redis.claim(key, ttl_seconds=1))
        self.assertFalse(other.claim(key, ttl_seconds=1))
        self.redis.release(key)
        self.assertTrue(other.claim(key, ttl_seconds=1))
        time.sleep(1.2)  # a mark that nobody removed expires
        self.assertTrue(self.redis.claim(key, ttl_seconds=1))
        self.redis.release(key)

    def test_a_server_that_goes_away_and_comes_back_is_used_again(self):
        use_case = self.use_case(self.redis, release=self.release)
        self.search(use_case=use_case)
        working = self.redis.client
        self.redis.client = RedisCache("redis://127.0.0.1:1/0").client  # the server is gone
        with self.assertLogs("App.modules.rag.infrastructure.cache.redis_cache", "WARNING"):
            self.assertEqual(len(self.search(use_case=use_case)["hits"]), 1)
        self.assertEqual(self.retriever.calls, 2)
        self.redis.client, self.redis.paused_until = working, 0  # it is back, and the pause is over
        self.assertEqual(len(self.search(use_case=use_case)["hits"]), 1)
        self.assertEqual((self.retriever.calls, self.outcomes), (2, ["miss", "miss", "hit"]))


if __name__ == "__main__":
    unittest.main()
