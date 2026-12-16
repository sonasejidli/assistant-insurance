"""Reranker scores are reused only for identical input, and a missing cache changes nothing."""

import json
import os
from time import sleep
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np

from App.modules.rag.application.services.retrieval import Candidate
from App.modules.rag.infrastructure.cache.redis_cache import RedisCache, open_cache
from App.modules.rag.infrastructure.retrieval import reranker
from tests.integration import integration


REVISION = "a" * 40


class MemoryCache:
    def __init__(self):
        self.values, self.ttl = {}, None

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, *, ttl_seconds):
        self.values[key], self.ttl = value, ttl_seconds


def candidates(*texts):
    return [Candidate(text, {"index": index}) for index, text in enumerate(texts)]


class ScoreCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = MemoryCache()
        self.enterContext(patch.object(reranker, "RERANK_MODEL_REVISION", REVISION))
        self.model = Mock()
        self.model.predict.side_effect = lambda pairs: np.asarray([1 / 3 + len(pair[1]) for pair in pairs], dtype="float32")
        self.enterContext(patch.object(reranker, "get_reranker", return_value=self.model))

    def rank(self, question="sual", texts=("bir", "iki iki", "üç üç üç"), cache=None):
        ranked = reranker.rerank_documents(question, candidates(*texts), cache=cache or self.cache)
        return [(document.page_content, document.metadata["reranker_score"]) for document in ranked]

    def test_a_repeated_question_is_scored_once_with_identical_results(self):
        first = self.rank()
        self.assertEqual(self.rank(), first)
        self.assertEqual(self.model.predict.call_count, 1)
        self.assertEqual(self.cache.ttl, reranker.RERANK_CACHE_TTL_SECONDS)

    def test_any_changed_input_is_scored_again(self):
        self.rank()
        self.rank(question="başqa sual")
        self.rank(texts=("bir", "iki iki", "dəyişdi"))
        self.rank(texts=("iki iki", "bir", "üç üç üç"))
        for name, value in (("RERANK_MODEL", "other"), ("RERANK_MODEL_REVISION", "b" * 40), ("RERANK_MAX_TOKENS", 64)):
            with patch.object(reranker, name, value):
                self.rank()
        self.assertEqual(self.model.predict.call_count, 7)
        self.assertEqual(len(self.cache.values), 7)

    def test_an_unpinned_model_is_never_cached(self):
        with patch.object(reranker, "RERANK_MODEL_REVISION", "main"):
            self.rank()
        self.assertEqual(self.cache.values, {})

    def test_damaged_entries_are_replaced(self):
        first = self.rank()
        key, = self.cache.values
        for damaged in (b"not json", b"[1.0]", b"[1.0, NaN, 2.0]", b'{"a": 1}', b'["a", "b", "c"]', b"\xff"):
            with self.subTest(damaged=damaged):
                self.cache.values[key] = damaged
                self.assertEqual(self.rank(), first)
                self.assertEqual(len(json.loads(self.cache.values[key])), 3)

    def test_keys_do_not_contain_the_question(self):
        self.rank(question="mənim maaşım 1000 manatdır")
        key, = self.cache.values
        self.assertRegex(key, r"^rag:rerank-scores:1:[0-9a-f]{64}$")
        self.assertNotIn("maaş", self.cache.values[key].decode())

    def test_failed_scoring_is_not_cached(self):
        self.model.predict.side_effect = RuntimeError("unavailable")
        self.assertEqual([item.page_content for item in reranker.rerank_documents("sual", candidates("a", "b"), cache=self.cache)], ["a", "b"])
        self.assertEqual(self.cache.values, {})

    def test_an_unreachable_server_changes_nothing(self):
        cache = open_cache("redis://:hidden-password@127.0.0.1:1/0")
        self.addCleanup(cache.close)
        with self.assertLogs("App.modules.rag.infrastructure.cache.redis_cache", "WARNING") as logs:
            result = self.rank(cache=cache)
        self.assertEqual(result, self.rank())
        self.assertNotIn("hidden-password", "".join(logs.output))

    def test_without_an_address_there_is_no_cache(self):
        self.assertIsNone(open_cache(""))


@integration("REDIS_TEST_URL")
class RedisCacheTests(unittest.TestCase):
    def test_values_are_kept_until_they_expire(self):
        cache = RedisCache(os.environ["REDIS_TEST_URL"])
        self.addCleanup(cache.close)
        key = f"test:{uuid4().hex}"
        self.assertIsNone(cache.get(key))
        cache.set(key, b"value", ttl_seconds=1)
        self.assertEqual(cache.get(key), b"value")
        sleep(1.2)
        self.assertIsNone(cache.get(key))
