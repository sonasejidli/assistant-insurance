"""The Qdrant adapter against a mocked client: what it sends, and how it reacts to failures."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from uuid import NAMESPACE_URL, uuid5

import httpx
import numpy as np
from qdrant_client import QdrantClient, models
from qdrant_client.common.client_exceptions import ResourceExhaustedResponse
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from App.modules.rag.infrastructure.retrieval import qdrant_index, text_retriever
from App.modules.rag.infrastructure.retrieval.embeddings import PassageInput
from tests.support import TERMINOLOGY, TEST_CONFIGURATION


def corpus(count):
    return [{"doc": "law.txt", "text": f"Maddə {number}"} for number in range(count)]


def unit_vectors(texts, kind):
    return np.tile([[1.0, 0.0]], (len(texts), 1)).astype("float32")


def status(code):
    return UnexpectedResponse(code, "", b"{}", httpx.Headers())


def transport(error):
    return ResponseHandlingException(error)


class FakeServer:
    """Keeps points in a dict behind a client mock that has the real method signatures."""

    def __init__(self):
        self.collections, self.client = {}, Mock(spec=QdrantClient)
        self.client.collection_exists.side_effect = lambda name: name in self.collections
        self.client.create_collection.side_effect = self.create
        self.client.get_collection.side_effect = lambda name: self.collections[name]["info"]
        self.client.get_collections.side_effect = lambda: SimpleNamespace(
            collections=[SimpleNamespace(name=name) for name in self.collections])
        self.client.upsert.side_effect = lambda name, points, **_: self.collections[name]["points"].update(
            {point.id: point for point in points})
        self.client.scroll.side_effect = lambda name, **_: (list(self.collections[name]["points"].values()), None)
        self.client.retrieve.side_effect = lambda name, ids, **_: [
            self.collections[name]["points"][i] for i in ids if i in self.collections[name]["points"]]
        self.client.query_points.return_value = SimpleNamespace(points=[])
        self.aliases = {}
        self.client.get_aliases.side_effect = lambda: SimpleNamespace(
            aliases=[SimpleNamespace(alias_name=name, collection_name=target) for name, target in self.aliases.items()])

    def create(self, name, vectors_config, metadata):
        self.collections[name] = {"points": {}, "info": SimpleNamespace(config=SimpleNamespace(
            params=SimpleNamespace(vectors=vectors_config), metadata=metadata))}


class AdapterCase(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.client = self.server.client
        self.constructor = self.enterContext(patch.object(qdrant_index, "QdrantClient", return_value=self.client))
        self.sleep = self.enterContext(patch.object(qdrant_index, "sleep"))
        self.enterContext(patch.multiple(qdrant_index, QDRANT_MODE="server", QDRANT_URL="http://qdrant:6333", QDRANT_PATH="",
                                         QDRANT_API_KEY="configured-key", QDRANT_COLLECTION="unit"))

    def build(self, chunks, encoder=unit_vectors, configuration=TEST_CONFIGURATION, build=True, **kwargs):
        return qdrant_index.QdrantIndex(chunks, [chunk["text"] for chunk in chunks], encoder,
                                        configuration=configuration, build=build, **kwargs)


class ConnectionTests(AdapterCase):
    def test_server_connection_uses_configured_url_key_and_timeout(self):
        with patch.object(qdrant_index, "QDRANT_TIMEOUT_SECONDS", 17):
            self.build(corpus(1))
        self.constructor.assert_called_once_with(url="http://qdrant:6333", api_key="configured-key", timeout=17)

    def test_an_empty_key_is_not_sent(self):
        with patch.object(qdrant_index, "QDRANT_API_KEY", ""):
            self.build(corpus(1))
        self.assertIsNone(self.constructor.call_args.kwargs["api_key"])

    def test_local_path_and_memory_are_used_only_when_chosen(self):
        for mode, path, expected in (("", "/tmp/index", call(path="/tmp/index")), ("memory", "", call(":memory:"))):
            with self.subTest(mode=mode), patch.multiple(qdrant_index, QDRANT_MODE=mode, QDRANT_URL="", QDRANT_PATH=path):
                self.constructor.reset_mock()
                self.build(corpus(1)).close()
                self.assertEqual(self.constructor.call_args_list, [expected])

    def test_missing_url_stops_the_start_before_the_model_is_loaded(self):
        with (patch.multiple(qdrant_index, QDRANT_MODE="", QDRANT_URL=""),
              patch.object(text_retriever, "load_chunks") as load, self.assertRaisesRegex(ValueError, "QDRANT_URL is not set")):
            text_retriever.TextRetriever(terminology=TERMINOLOGY)
        load.assert_not_called()
        self.constructor.assert_not_called()

    def test_unreachable_server_and_rejected_key_have_clear_errors(self):
        for error, message in ((transport(httpx.ConnectError("refused")), "Cannot use the Qdrant server.*ConnectError"),
                               (status(401), "rejected QDRANT_API_KEY"), (status(403), "rejected QDRANT_API_KEY")):
            with self.subTest(message=message):
                self.client.close.reset_mock()
                self.client.get_collections.side_effect = error
                with self.assertRaisesRegex(RuntimeError, message) as caught:
                    self.build(corpus(1))
                self.assertNotIn("configured-key", str(caught.exception))
                self.client.close.assert_called_once_with()

    def test_client_is_closed_when_indexing_fails(self):
        with self.assertRaises(ValueError):
            self.build([])
        self.client.close.assert_called_once_with()


class IndexingTests(AdapterCase):
    def test_collection_matches_the_embedding_model(self):
        index = self.build(corpus(1))
        call = self.client.create_collection.call_args
        self.assertEqual(call.args, (index.collection,))
        self.assertEqual(call.kwargs["vectors_config"], models.VectorParams(size=2, distance=models.Distance.DOT))
        self.assertEqual(call.kwargs["metadata"]["embedding_fingerprint"], index.embedding_fingerprint)
        self.assertRegex(index.collection, r"^unit_[0-9a-f]{24}$")

    def test_upload_is_batched_waits_and_has_stable_unique_ids(self):
        with patch.object(qdrant_index, "BATCH_SIZE", 2):
            first = self.build(corpus(5))
        calls = self.client.upsert.call_args_list
        self.assertEqual([len(call.args[1]) for call in calls], [2, 2, 1])
        self.assertTrue(all(call.kwargs["wait"] for call in calls))
        ids = [point.id for call in calls for point in call.args[1]]
        self.assertEqual(len(set(ids)), 5)
        document = uuid5(NAMESPACE_URL, "insurance-document:law.txt")
        self.assertEqual(first.point_ids[0], str(uuid5(NAMESPACE_URL, f"{document}:0")))
        self.client.upsert.reset_mock()
        self.assertEqual(self.build(corpus(5)).point_ids, first.point_ids)
        self.client.upsert.assert_not_called()

    def test_missing_metadata_still_gives_a_complete_payload(self):
        index = self.build([{"doc": "law.pdf", "text": "Mətn", "metadata": None}])
        payload = self.client.upsert.call_args.args[1][0].payload
        self.assertEqual((payload["document_name"], payload["document_type"], payload["text"], payload["original_text"]),
                         ("law.pdf", "pdf", "Mətn", "Mətn"))
        self.assertEqual((payload["page_number"], payload["article_number"], payload["references"]), (None, None, []))
        self.assertEqual(payload["source_url"], "/documents/law.pdf/pdf")
        self.assertEqual(payload["embedding_fingerprint"], index.embedding_fingerprint)

    def test_duplicate_or_invalid_ids_are_rejected_before_encoding(self):
        valid = str(uuid5(NAMESPACE_URL, "passage"))
        for ids, message in (([valid, valid], "unique"), (["chunk-1"], "UUID"), ([valid.upper()], "UUID")):
            with self.subTest(ids=ids):
                encoder = Mock()
                chunks = [{"doc": "a.txt", "text": "A", "metadata": {"chunk_id": value}} for value in ids]
                with self.assertRaisesRegex(ValueError, message):
                    self.build(chunks, encoder)
                encoder.assert_not_called()
                self.client.create_collection.assert_not_called()

    def test_invalid_vectors_are_never_uploaded(self):
        for vectors, message in (([[1.0, 0.0, 0.0]], "invalid vectors"), ([[1.0, 0.0]] * 2, "invalid vectors"),
                                 ([[float("nan"), 0.0]], "invalid vectors"), ([[3.0, 0.0]], "not normalized"),
                                 ([[0.0, 0.0]], "not normalized")):
            with self.subTest(vectors=vectors), self.assertRaisesRegex(ValueError, message):
                self.build(corpus(1), Mock(return_value=vectors))
        self.client.create_collection.assert_not_called()
        self.client.upsert.assert_not_called()

    def test_interrupted_encoding_keeps_finished_batches(self):
        encoded = []

        def stops_in_third_batch(texts, kind):
            if len(encoded) == 4:
                raise RuntimeError("interrupted")
            encoded.extend(texts)
            return unit_vectors(texts, kind)

        with patch.object(qdrant_index, "ENCODE_BATCH_SIZE", 2):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.build(corpus(6), stops_in_third_batch)
            resumed = Mock(side_effect=unit_vectors)
            self.build(corpus(6), resumed)
        remaining = [text for call in resumed.call_args_list for text in call.args[0]]
        self.assertEqual(sorted(encoded + remaining), [chunk["text"] for chunk in corpus(6)])
        self.assertEqual(len(remaining), 2)

    def test_identical_texts_are_encoded_once(self):
        encoder = Mock(side_effect=unit_vectors)
        self.build([{"doc": "a.txt", "text": "Eyni"}, {"doc": "b.txt", "text": "Eyni"}], encoder)
        encoder.assert_called_once_with(["Eyni"], kind="passage")
        self.assertEqual(len(self.client.upsert.call_args.args[1]), 2)

    def test_points_are_uploaded_in_document_order(self):
        """Qdrant may return equal scores in insertion order, so repeated texts must not be moved together."""
        chunks = [{"doc": f"{number}.txt", "text": text} for number, text in enumerate(["a", "b", "a", "c", "b", "d", "a"])]
        with patch.object(qdrant_index, "ENCODE_BATCH_SIZE", 2):
            index = self.build(chunks)
        uploaded = [point.id for call in self.client.upsert.call_args_list for point in call.args[1]]
        self.assertEqual(uploaded, index.point_ids)

    def test_stored_configuration_may_change_json_types(self):
        configuration = {**TEST_CONFIGURATION, "pooling": ("mean", "tokens")}
        index = self.build(corpus(1), configuration=configuration)
        stored = self.server.collections[index.collection]["info"].config.metadata
        stored["embedding_configuration"] = {**configuration, "pooling": ["mean", "tokens"]}
        self.client.upsert.reset_mock()
        self.assertEqual(self.build(corpus(1), configuration=configuration).collection, index.collection)
        self.client.upsert.assert_not_called()

    def test_existing_collection_with_another_size_or_distance_is_refused(self):
        index = self.build(corpus(1))
        params = self.server.collections[index.collection]["info"].config.params
        for wrong in (models.VectorParams(size=3, distance=models.Distance.DOT),
                      models.VectorParams(size=2, distance=models.Distance.EUCLID)):
            with self.subTest(wrong=wrong):
                params.vectors = wrong
                with self.assertRaisesRegex(RuntimeError, "Incompatible configuration"):
                    self.build(corpus(1))

    def test_collection_created_by_another_process_is_joined(self):
        def lose_the_race(name, **kwargs):
            self.server.create(name, **kwargs)
            raise status(409)

        self.client.create_collection.side_effect = lose_the_race
        index = self.build(corpus(2))
        self.assertEqual(len(self.server.collections[index.collection]["points"]), 2)

    def test_other_creation_errors_are_reported(self):
        self.client.create_collection.side_effect = status(400)
        with self.assertRaises(UnexpectedResponse):
            self.build(corpus(1))


class PreparedIndexTests(AdapterCase):
    """What the API does at startup when the index on the server is not the one it expects."""

    configuration = {"model_repository": "model", "model_revision": "a", "dimensions": 2, "pooling": ("mean",),
                     "encoding": {"libraries": {"torch": "1", "transformers": "5"}}}

    def prepare(self, count=3):
        index = self.build(corpus(count), configuration=self.configuration)
        self.server.aliases["unit_active"] = index.collection
        self.client.upsert.reset_mock()
        self.client.create_collection.reset_mock()
        return index

    def start(self, count=3, **changes):
        """Start as the API does: it may read the index but never encode or write."""
        try:
            return self.build(corpus(count), Mock(side_effect=AssertionError("encoded")),
                              {**self.configuration, **changes}, build=None)
        finally:
            self.client.upsert.assert_not_called()
            self.client.create_collection.assert_not_called()

    def test_matching_index_is_used_quietly(self):
        expected = self.prepare()
        with self.assertNoLogs(qdrant_index.log, "WARNING"):
            self.assertEqual(self.start().collection, expected.collection)

    def test_first_start_without_an_index_says_what_to_run(self):
        with self.assertRaisesRegex(qdrant_index.IndexNotReady, "0/3 validated points.*App.prepare_index"):
            self.start()

    def test_library_change_is_reported_and_the_old_index_keeps_serving(self):
        active = self.prepare()
        with self.assertLogs(qdrant_index.log, "ERROR") as logs:
            index = self.start(encoding={"libraries": {"torch": "2", "transformers": "5"}})
        self.assertEqual(index.collection, active.collection)
        self.assertIn("encoding.libraries.torch: stored '1', current '2'", "".join(logs.output))
        self.assertNotIn("transformers", "".join(logs.output))
        index.search([1.0, 0.0], [0, 1, 2], 1)
        self.assertEqual(self.client.query_points.call_args.args, (active.collection,))

    def test_another_model_revision_or_size_is_refused(self):
        self.prepare()
        for changes, name in (({"model_revision": "b"}, "model_revision"), ({"dimensions": 3}, "dimensions"),
                              ({"model_repository": "other"}, "model_repository")):
            with (self.subTest(name=name), self.assertLogs(qdrant_index.log, "ERROR") as logs,
                  self.assertRaises(qdrant_index.IndexNotReady)):
                self.start(**changes)
            self.assertIn(f"{name}: stored", "".join(logs.output))

    def test_changed_documents_are_refused(self):
        self.prepare()
        with self.assertLogs(qdrant_index.log, "ERROR") as logs, self.assertRaises(qdrant_index.IndexNotReady):
            self.start(count=4)
        self.assertIn("documents or their metadata have changed", "".join(logs.output))

    def test_incomplete_active_index_is_refused(self):
        active = self.prepare()
        self.server.collections[active.collection]["points"].popitem()
        with self.assertLogs(qdrant_index.log, "ERROR"), self.assertRaises(qdrant_index.IndexNotReady):
            self.start(encoding={"libraries": {"torch": "2", "transformers": "5"}})

    def test_strict_mode_does_not_use_an_outdated_index(self):
        self.prepare()
        with (patch.dict("os.environ", {"RAG_REQUIRE_PREPARED_INDEX": "1"}), self.assertLogs(qdrant_index.log, "ERROR"),
              self.assertRaises(qdrant_index.IndexNotReady)):
            self.start(encoding={"libraries": {"torch": "2", "transformers": "5"}})


class RetryTests(AdapterCase):
    def test_slow_or_busy_upload_is_repeated(self):
        store = self.client.upsert.side_effect
        for failure in (transport(httpx.ReadTimeout("slow")), transport(httpx.ConnectError("down")), status(503),
                        ResourceExhaustedResponse("busy", 1)):
            with self.subTest(failure=failure):
                self.server.collections.clear()
                attempts = iter([failure])

                def flaky(name, points, **kwargs):
                    if (error := next(attempts, None)) is not None:
                        raise error
                    return store(name, points, **kwargs)

                self.client.upsert.side_effect = flaky
                encoder = Mock(side_effect=unit_vectors)
                with self.assertLogs(qdrant_index.log, "WARNING"):
                    index = self.build(corpus(2), encoder)
                self.assertEqual(len(self.server.collections[index.collection]["points"]), 2)
                encoder.assert_called_once()

    def test_permanent_errors_are_not_repeated_and_retries_are_bounded(self):
        for failure, attempts in ((status(400), 1), (status(401), 1), (status(503), 4)):
            with self.subTest(failure=failure):
                self.server.collections.clear()
                self.client.upsert.reset_mock()
                self.client.upsert.side_effect = failure
                with self.assertRaises(UnexpectedResponse):
                    self.build(corpus(1))
                self.assertEqual(self.client.upsert.call_count, attempts)

    def test_search_retries_a_dropped_connection_but_not_a_timeout(self):
        index = self.build(corpus(1))
        for failure, attempts in ((httpx.ConnectError("down"), 2), (httpx.ReadTimeout("slow"), 1)):
            with self.subTest(failure=failure):
                self.client.query_points.reset_mock()
                self.client.query_points.side_effect = transport(failure)
                with self.assertRaises(ResponseHandlingException):
                    index.search([1.0, 0.0], [0], 1)
                self.assertEqual(self.client.query_points.call_count, attempts)


class SearchTests(AdapterCase):
    def answer(self, *points):
        self.client.query_points.return_value = SimpleNamespace(
            points=[SimpleNamespace(id=point_id, score=score) for point_id, score in points])

    def test_request_carries_limit_threshold_and_exactness(self):
        index = self.build(corpus(3))
        index.search([1.0, 0.0], [0, 1, 2], 2, exact=True, score_threshold=0.25)
        call = self.client.query_points.call_args
        self.assertEqual(call.args, (index.collection,))
        self.assertEqual((call.kwargs["query"], call.kwargs["limit"], call.kwargs["score_threshold"]), ([1.0, 0.0], 2, 0.25))
        self.assertTrue(call.kwargs["search_params"].exact)
        self.assertIsNone(call.kwargs["query_filter"])
        self.assertEqual(call.kwargs["timeout"], qdrant_index.SEARCH_TIMEOUT_SECONDS)

    def test_restricted_search_filters_by_point_id(self):
        index = self.build(corpus(3))
        index.search([1.0, 0.0], [2, 0], 5)
        condition, = self.client.query_points.call_args.kwargs["query_filter"].must
        self.assertEqual(condition.has_id, [index.point_ids[2], index.point_ids[0]])
        self.assertEqual(self.client.query_points.call_args.kwargs["limit"], 2)

    def test_nothing_eligible_or_requested_makes_no_request(self):
        index = self.build(corpus(1))
        self.assertEqual(index.search([1.0, 0.0], [], 5), [])
        self.assertEqual(index.search([1.0, 0.0], [0], 0), [])
        self.client.query_points.assert_not_called()

    def test_parent_keeps_its_best_child_and_ties_are_ordered(self):
        parts = [[PassageInput("a", 0, 1, 2, 1), PassageInput("b", 1, 2, 2, 1)], [PassageInput("c", 0, 1, 1, 1)],
                 [PassageInput("d", 0, 1, 1, 1)]]
        index = self.build(corpus(3), passages=parts)
        first, second = index.ids_by_parent[0]
        self.answer((index.point_ids[2], 0.7), (second, 0.9), (index.point_ids[1], 0.7), (first, 0.2))
        self.assertEqual(index.search([1.0, 0.0], [0, 1, 2], 3), [(0, 0.9), (1, 0.7), (2, 0.7)])
        self.assertEqual(self.client.query_points.call_args.kwargs["limit"], 4)
        self.assertEqual(index.search([1.0, 0.0], [0, 1, 2], 1), [(0, 0.9)])
        self.assertEqual(self.client.query_points.call_args.kwargs["limit"], 2)

    def test_unknown_point_is_ignored(self):
        index = self.build(corpus(1))
        self.answer(("00000000-0000-0000-0000-000000000000", 1.0), (index.point_ids[0], 0.5))
        with self.assertLogs(qdrant_index.log, "WARNING"):
            self.assertEqual(index.search([1.0, 0.0], [0], 2), [(0, 0.5)])

    def test_no_matches_gives_an_empty_ranking(self):
        self.assertEqual(self.build(corpus(1)).search([1.0, 0.0], [0], 1), [])
