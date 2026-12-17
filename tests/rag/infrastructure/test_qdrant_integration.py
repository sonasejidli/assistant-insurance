"""The Qdrant adapter against real Qdrant: in memory always, and on a server when QDRANT_TEST_URL is set.

    docker run --rm -p 127.0.0.1:16333:6333 qdrant/qdrant:v1.18.0
    QDRANT_TEST_URL=http://127.0.0.1:16333 python -m unittest discover -s tests

Each test uses its own collection prefix and deletes only collections with that prefix.
"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import numpy as np
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from App.modules.rag.infrastructure.retrieval import qdrant_collections, qdrant_index
from App.modules.rag.infrastructure.retrieval.embeddings import PassageInput
from evaluation.export_real_insurance_snapshot import export_archives
from tests.integration import integration
from tests.support import TEST_CONFIGURATION


SERVER = os.getenv("QDRANT_TEST_URL", "")
API_KEY = os.getenv("QDRANT_TEST_API_KEY", "")
VECTORS = {"İcbari sığorta": [1.0, 0.0], "Tibbi sığorta": [0.8, 0.6], "Həyat sığortası": [0.0, 1.0],
           "Əks mənalı": [-1.0, 0.0]}


def encode(texts, kind):
    return np.asarray([VECTORS.get(text, [1.0, 0.0]) for text in texts], dtype="float32")


def chunks(texts=tuple(VECTORS)):
    return [{"doc": f"{number}.txt", "text": text} for number, text in enumerate(texts)]


class QdrantBehaviour:
    """Runs unchanged against each kind of Qdrant."""

    mode, url = "memory", ""

    def setUp(self):
        self.prefix = f"test_{uuid4().hex[:12]}"
        self.enterContext(patch.multiple(qdrant_index, QDRANT_MODE=self.mode, QDRANT_URL=self.url, QDRANT_PATH="", QDRANT_API_KEY=API_KEY,
                                         QDRANT_COLLECTION=self.prefix))

    def build(self, items=None, encoder=encode, configuration=TEST_CONFIGURATION, **kwargs):
        items = chunks() if items is None else items
        kwargs.setdefault("build", True)
        index = qdrant_index.QdrantIndex(items, [item["text"] for item in items], encoder,
                                         configuration=configuration, **kwargs)
        self.addCleanup(index.close)
        return index

    def assert_ranking(self, actual, expected):
        self.assertEqual([position for position, _ in actual], [position for position, _ in expected])
        for (_, score), (_, wanted) in zip(actual, expected, strict=True):
            self.assertAlmostEqual(score, wanted, places=5)

    def test_created_collection_has_the_model_size_distance_and_metadata(self):
        index = self.build()
        config = index.client.get_collection(index.collection).config
        self.assertEqual((config.params.vectors.size, config.params.vectors.distance), (2, models.Distance.DOT))
        self.assertEqual(config.metadata["embedding_fingerprint"], index.embedding_fingerprint)
        self.assertEqual(index.client.count(index.collection).count, 4)

    def test_search_ranks_by_cosine_similarity_and_respects_the_limit(self):
        index = self.build()
        everything = [(0, 1.0), (1, 0.8), (2, 0.0), (3, -1.0)]
        for exact in (False, True):
            with self.subTest(exact=exact):
                self.assert_ranking(index.search([1.0, 0.0], [0, 1, 2, 3], 10, exact=exact), everything)
                self.assert_ranking(index.search([1.0, 0.0], [0, 1, 2, 3], 2, exact=exact), everything[:2])

    def test_threshold_removes_weaker_matches(self):
        index = self.build()
        self.assert_ranking(index.search([1.0, 0.0], [0, 1, 2, 3], 10, score_threshold=0.5), [(0, 1.0), (1, 0.8)])
        # The default threshold of zero is a real limit, not "no limit".
        self.assertNotIn(3, dict(index.search([1.0, 0.0], [0, 1, 2, 3], 10, score_threshold=0.0)))
        self.assertEqual(index.search([0.0, -1.0], [0, 1, 2], 10, score_threshold=0.5), [])

    def test_filter_applies_before_the_limit(self):
        index = self.build()
        self.assert_ranking(index.search([1.0, 0.0], [2, 3], 1), [(2, 0.0)])
        self.assert_ranking(index.search([1.0, 0.0], [3, 1], 5), [(1, 0.8), (3, -1.0)])

    def test_child_matches_do_not_crowd_out_other_parents(self):
        strong = [PassageInput("İcbari sığorta", n, n + 1, 5, 5) for n in range(4)]
        weak = [PassageInput("Tibbi sığorta", 0, 1, 5, 5)]
        index = self.build(chunks(("Uzun mətn", "Qısa mətn")), passages=[strong, weak])
        self.assertEqual(index.client.count(index.collection).count, 5)
        self.assert_ranking(index.search([1.0, 0.0], [0, 1], 2), [(0, 1.0), (1, 0.8)])

    def test_missing_metadata_is_stored_as_explicit_nulls(self):
        index = self.build([{"doc": "law.pdf", "text": "Mətn", "metadata": None}])
        record, = index.client.retrieve(index.collection, index.point_ids, with_payload=True)
        self.assertEqual((record.payload["document_name"], record.payload["page_number"]), ("law.pdf", None))
        self.assert_ranking(index.search([1.0, 0.0], [0], 1), [(0, 1.0)])

    def test_non_existent_ids_return_nothing_and_foreign_points_are_ignored(self):
        index = self.build()
        unknown = str(uuid4())
        self.assertEqual(index.client.retrieve(index.collection, [unknown]), [])
        index.client.upsert(index.collection, [models.PointStruct(id=unknown, vector=[1.0, 0.0])], wait=True)
        with self.assertLogs(qdrant_index.log, "WARNING"):
            ranked = index.search([1.0, 0.0], [0, 1, 2, 3], 4)
        self.assertEqual(ranked[0][0], 0)

    def test_wrong_query_dimension_is_an_error(self):
        index = self.build()
        with self.assertRaises((UnexpectedResponse, ValueError)):
            index.search([1.0, 0.0, 0.0], [0, 1, 2, 3], 1)

    def test_empty_corpus_is_refused_and_creates_nothing(self):
        with self.assertRaisesRegex(ValueError, "one embedding input per chunk"):
            self.build([])


class PersistentBehaviour(QdrantBehaviour):
    """Behaviour that needs the data to outlive one client."""

    def test_second_start_reuses_the_index_without_encoding_or_duplicates(self):
        configuration = {**TEST_CONFIGURATION, "pooling": ("mean", "tokens"), "limit": int(1e30)}
        first = self.build(configuration=configuration)
        first.close()
        second = self.build(encoder=Mock(side_effect=AssertionError("encoded again")), configuration=configuration)
        self.assertEqual(second.collection, first.collection)
        self.assertEqual(second.client.count(second.collection).count, 4)

    def test_deleted_point_is_not_found_and_is_restored_on_the_next_start(self):
        first = self.build()
        first.client.delete(first.collection, [first.point_ids[0]], wait=True)
        self.assert_ranking(first.search([1.0, 0.0], [0, 1, 2, 3], 1), [(1, 0.8)])
        self.assertEqual(first.search([1.0, 0.0], [0], 1), [])
        first.close()
        encoder = Mock(side_effect=encode)
        second = self.build(encoder=encoder)
        encoder.assert_called_once_with(["İcbari sığorta"], kind="passage")
        self.assert_ranking(second.search([1.0, 0.0], [0, 1, 2, 3], 1), [(0, 1.0)])

    def test_empty_existing_collection_is_filled(self):
        first = self.build()
        first.client.delete(first.collection, first.point_ids, wait=True)
        self.assertEqual(first.client.count(first.collection).count, 0)
        self.assertEqual(first.search([1.0, 0.0], [0, 1, 2, 3], 3), [])
        first.close()
        second = self.build()
        self.assertEqual(second.client.count(second.collection).count, 4)

    def test_deleted_collection_is_an_error_until_it_is_rebuilt(self):
        first = self.build()
        first.client.delete_collection(first.collection)
        with self.assertRaises((UnexpectedResponse, ValueError)):
            first.search([1.0, 0.0], [0], 1)
        first.close()
        self.assertEqual(len(self.build().search([1.0, 0.0], [0, 1, 2, 3], 4)), 4)

    def test_foreign_point_stops_the_next_start(self):
        first = self.build()
        first.client.upsert(first.collection, [models.PointStruct(id=str(uuid4()), vector=[1.0, 0.0])], wait=True)
        first.close()
        with self.assertRaisesRegex(RuntimeError, "Incompatible point"):
            self.build()

    def test_changed_corpus_reuses_vectors_and_keeps_the_old_collection(self):
        first = self.build()
        first.close()
        encoder = Mock(side_effect=encode)
        second = self.build(chunks(("Tibbi sığorta", "Yeni mətn")), encoder)
        encoder.assert_called_once_with(["Yeni mətn"], kind="passage")
        self.assertNotEqual(second.collection, first.collection)
        self.assertTrue(second.client.collection_exists(first.collection))
        self.assert_ranking(second.search([1.0, 0.0], [0, 1], 2), [(1, 1.0), (0, 0.8)])


    def collections(self, index):
        with patch.object(qdrant_collections, "QDRANT_COLLECTION", self.prefix):
            return {item["name"]: (item["role"], item["points"]) for item in qdrant_collections.overview(index.client)}

    def activate(self, index):
        with patch.object(qdrant_collections, "QDRANT_COLLECTION", self.prefix):
            return qdrant_collections.activate(index.client, index.collection)

    def test_alias_switches_only_when_asked_and_remembers_the_previous_collection(self):
        first = self.build()
        self.assertEqual(self.collections(first), {first.collection: ("old", 4)})
        self.assertIsNone(self.activate(first))
        self.assertIsNone(self.activate(first))
        first.close()
        second = self.build(chunks(("Tibbi sığorta",)))
        self.assertEqual(self.collections(second), {first.collection: ("active", 4), second.collection: ("old", 1)})
        self.assertEqual(self.activate(second), first.collection)
        self.assertEqual(self.collections(second), {first.collection: ("previous", 4), second.collection: ("active", 1)})
        self.assertEqual(second.client.count(f"{self.prefix}_active").count, 1)
        second.close()
        third = self.build(chunks(("Həyat sığortası", "Tibbi sığorta")))
        self.assertEqual(self.activate(third), second.collection)
        self.assertEqual(self.collections(third), {
            first.collection: ("old", 4), second.collection: ("previous", 1), third.collection: ("active", 2)})

    def test_cleanup_deletes_only_this_applications_old_collections(self):
        indexes = []
        for texts in (("İcbari sığorta",), ("Tibbi sığorta",), ("Həyat sığortası",)):
            if indexes:
                indexes[-1].close()
            indexes.append(self.build(chunks(texts)))
            self.activate(indexes[-1])
        first, second, third = indexes
        other = f"{self.prefix}_notes"
        third.client.create_collection(other, vectors_config=models.VectorParams(size=2, distance=models.Distance.DOT))
        with patch.object(qdrant_collections, "QDRANT_COLLECTION", self.prefix):
            self.assertEqual(qdrant_collections.delete_old(third.client), [first.collection])
            self.assertEqual(qdrant_collections.delete_old(third.client), [])
        self.assertEqual({item.name for item in third.client.get_collections().collections if item.name.startswith(self.prefix)},
                         {second.collection, third.collection, other})
        self.assertEqual(len(third.search([1.0, 0.0], [0], 1)), 1)

    def test_cleanup_refuses_without_an_active_collection(self):
        index = self.build()
        with (patch.object(qdrant_collections, "QDRANT_COLLECTION", self.prefix),
              self.assertRaisesRegex(RuntimeError, "nothing was deleted")):
            qdrant_collections.delete_old(index.client)
        self.assertEqual(len(self.collections(index)), 1)


class InMemoryQdrantTests(QdrantBehaviour, unittest.TestCase):
    pass


class LocalPathQdrantTests(PersistentBehaviour, unittest.TestCase):
    mode = "local"

    def setUp(self):
        super().setUp()
        folder = self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.object(qdrant_index, "QDRANT_PATH", folder))


@integration("QDRANT_TEST_URL")
class ServerQdrantTests(PersistentBehaviour, unittest.TestCase):
    mode, url = "server", SERVER

    @classmethod
    def setUpClass(cls):
        httpx.get(f"{SERVER}/readyz", timeout=5).raise_for_status()  # one clear error instead of many slow ones

    def setUp(self):
        super().setUp()
        self.addCleanup(self.delete_test_collections)

    def delete_test_collections(self):
        client = QdrantClient(url=SERVER, api_key=API_KEY or None, timeout=30)
        for item in client.get_collections().collections:
            if item.name.startswith(self.prefix + "_"):
                client.delete_collection(item.name)
        client.close()

    def test_old_index_answers_while_a_new_one_is_built_and_after_the_switch(self):
        running = self.build()
        self.activate(running)
        answers = []

        def encode_while_searching(texts, kind):
            answers.append(running.search([1.0, 0.0], [0, 1, 2, 3], 2))
            return encode(texts, kind)

        with patch.object(qdrant_index, "ENCODE_BATCH_SIZE", 1):
            new = self.build(chunks(("Yeni mətn", "Başqa mətn", "Üçüncü mətn")), encode_while_searching)
        self.activate(new)
        answers.append(running.search([1.0, 0.0], [0, 1, 2, 3], 2))
        self.assertEqual(len(answers), 4)
        for answer in answers:
            self.assert_ranking(answer, [(0, 1.0), (1, 0.8)])

    def test_api_start_serves_the_active_index_after_a_library_change(self):
        configuration = {**TEST_CONFIGURATION, "encoding": {"libraries": {"torch": "1"}}}
        active = self.build(configuration=configuration)
        self.activate(active)
        unused = Mock(side_effect=AssertionError("encoded"))
        with self.assertLogs(qdrant_index.log, "ERROR"):
            index = self.build(encoder=unused, build=None,
                               configuration={**configuration, "encoding": {"libraries": {"torch": "2"}}})
        self.assertEqual(index.collection, active.collection)
        self.assert_ranking(index.search([1.0, 0.0], [0, 1, 2, 3], 1), [(0, 1.0)])
        with self.assertLogs(qdrant_index.log, "ERROR"), self.assertRaises(qdrant_index.IndexNotReady):
            self.build(encoder=unused, build=None, configuration={**configuration, "model_repository": "other"})

    def test_interrupted_connection_during_upload_recovers(self):
        send, uploads = httpx.Client.send, []

        def drop_second_upload(client, request, **kwargs):
            if request.method == "PUT" and request.url.path.endswith("/points"):
                uploads.append(request)
                if len(uploads) == 2:
                    raise httpx.ReadTimeout("slow")
            return send(client, request, **kwargs)

        texts = [f"Mətn {number}" for number in range(6)]
        encoder = Mock(side_effect=encode)
        with (patch.object(httpx.Client, "send", drop_second_upload), patch.object(qdrant_index, "BATCH_SIZE", 2),
              patch.object(qdrant_index, "sleep"), self.assertLogs(qdrant_index.log, "WARNING")):
            index = self.build(chunks(texts), encoder)
        encoder.assert_called_once()
        self.assertEqual(len(uploads), 4)
        self.assertEqual(index.client.count(index.collection).count, 6)

    def test_full_size_vectors_and_batches(self):
        count, size = 300, 1024
        vectors = np.random.default_rng(7).normal(size=(count, size)).astype("float32")
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        position = {f"Mətn {number}": number for number in range(count)}
        index = self.build(chunks(position), lambda texts, kind: vectors[[position[text] for text in texts]],
                           {"model_repository": "full-size", "dimensions": size})
        self.assertEqual(index.client.count(index.collection).count, count)
        query = vectors[42]
        expected = sorted(range(0, count, 3), key=lambda number: -float(vectors[number] @ query))[:10]
        ranked = index.search(query.tolist(), list(range(0, count, 3)), 10, exact=True)
        self.assertEqual([number for number, _ in ranked], expected)
        self.assertAlmostEqual(dict(ranked)[42], 1.0, places=5)

    def test_export_script_reads_every_point(self):
        first, second = self.build(), self.build(chunks(("Tibbi sığorta",)))
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"QDRANT_API_KEY": API_KEY}):
            target = Path(folder) / "vectors.jsonl"
            export_archives(SERVER, [first.collection, second.collection], target)
            rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["points"] for row in rows if "points" in row], [4, 1])
        self.assertEqual(sum("vector" in row for row in rows), 5)
