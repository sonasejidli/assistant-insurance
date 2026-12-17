"""The models are large, so a process loads each one once and every application shares it."""

from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier
from time import sleep
import unittest
from unittest.mock import Mock, patch

from App.modules.rag.infrastructure.retrieval import embeddings, reranker


class ModelLoadingTests(unittest.TestCase):
    def load_together(self, get):
        start = Barrier(4)

        def load(_):
            start.wait(5)
            return get()

        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(load, range(4)))

    def test_simultaneous_first_uses_load_the_embedding_model_once(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.multiple(embeddings, _model=None, _model_revision=None, EMBED_MODEL=folder))
        with patch.object(embeddings, "SentenceTransformer", side_effect=lambda *_: sleep(0.05) or Mock()) as loader:
            models = self.load_together(embeddings.get_model)
        loader.assert_called_once()
        self.assertEqual(len(set(map(id, models))), 1)

    def test_simultaneous_first_uses_load_the_reranker_once(self):
        reranker.load_reranker.cache_clear()
        self.addCleanup(reranker.load_reranker.cache_clear)
        with patch.object(reranker, "CrossEncoder", side_effect=lambda *_, **__: sleep(0.05) or Mock()) as loader:
            models = self.load_together(reranker.get_reranker)
        loader.assert_called_once()
        self.assertEqual(len(set(map(id, models))), 1)


if __name__ == "__main__":
    unittest.main()
