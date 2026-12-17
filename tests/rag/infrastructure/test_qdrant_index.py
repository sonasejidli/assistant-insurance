import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
from qdrant_client import QdrantClient

from App.modules.rag.domain.legal import documents
from App.modules.rag.infrastructure.retrieval import qdrant_index, text_retriever
from tests.support import indexed, RetrieverCase, TERMINOLOGY, TEST_CONFIGURATION


class QdrantPayloadTests(RetrieverCase):
    def test_qdrant_stores_source_payload_and_filters_semantic_candidates(self):
        from App.modules.rag.domain.legal.document_parser import process_document

        chunks = process_document("", "law.pdf", pages=[
            "Maddə 1. Müddəalar\n1.1. Birinci hissə.",
            "1.2. Article 1.1 applies.\nİkinci hissə.",
        ])["chunks"]
        vectors = np.array([[0.0, 1.0], [0.0, 1.0], [1.0, 0.0]], dtype="float32")
        with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
            text_retriever, "embed", return_value=vectors
        ):
            retriever = text_retriever.TextRetriever(terminology=TERMINOLOGY)
        self.addCleanup(retriever.close)
        index = retriever.vector_index
        self.assertEqual(index.search([1.0, 0.0], [0, 1, 2], 1), [(2, 1.0)])
        self.assertEqual(index.search([1.0, 0.0], [1], 1), [(1, 0.0)])
        payload = index.client.retrieve(index.collection, [index.point_ids[2]], with_payload=True)[0].payload
        self.assertEqual(payload["document_name"], "law.pdf")
        self.assertEqual(payload["document_id"], chunks[0]["metadata"]["document_id"])
        self.assertEqual(payload["document_type"], "pdf")
        self.assertEqual(payload["page_number"], 2)
        self.assertEqual(payload["article_number"], "1")
        self.assertEqual(payload["section_title"], "Müddəalar")
        self.assertEqual(payload["chunk_id"], index.point_ids[2])
        self.assertEqual(payload["original_text"], "1.2. Article 1.1 applies.\nİkinci hissə.")
        self.assertEqual(payload["references"][0]["target_chunk_id"], index.point_ids[1])
        self.assertEqual(payload["source_url"], "/documents/law.pdf/pdf#page=2")


class QdrantIndexTests(unittest.TestCase):
    def test_qdrant_reuses_complete_persistent_collection(self):
        chunks = [{"doc": "law.txt", "text": "Qanun"}]
        encoder = Mock(return_value=np.array([[1.0, 0.0]], dtype="float32"))
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_PATH=directory, QDRANT_URL=""
        ):
            first = qdrant_index.QdrantIndex(chunks, ["Qanun"], encoder, configuration=TEST_CONFIGURATION)
            first.close()
            reopened = qdrant_index.QdrantIndex(chunks, ["Qanun"], encoder, configuration=TEST_CONFIGURATION)
            try:
                self.assertEqual(reopened.collection, first.collection)
                self.assertEqual(reopened.search([1.0, 0.0], [0], 1), [(0, 1.0)])
            finally:
                reopened.close()
        encoder.assert_called_once_with(["Qanun"], kind="passage")

    def test_indexes_in_one_process_share_a_local_folder(self):
        chunks = [{"doc": "law.txt", "text": "Qanun"}]
        encoder = Mock(return_value=np.array([[1.0, 0.0]], dtype="float32"))

        def build():
            return qdrant_index.QdrantIndex(chunks, ["Qanun"], encoder, configuration=TEST_CONFIGURATION)

        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_PATH=directory, QDRANT_URL=""
        ):
            with ThreadPoolExecutor(2) as pool:
                first, second = pool.map(lambda _: build(), range(2))
            encoder.assert_called_once()  # the second index reuses the vectors of the first
            with self.assertRaises(ValueError):
                qdrant_index.QdrantIndex([], [], encoder, configuration=TEST_CONFIGURATION)
            first.close()
            first.close()  # closing twice must not take the client away from the second index
            self.assertEqual(second.search([1.0, 0.0], [0], 1), [(0, 1.0)])
            second.close()
            self.assertNotIn(Path(directory).resolve(), qdrant_index.local_clients.entries)
            QdrantClient(path=directory).close()  # fails while the folder is still locked

    def test_qdrant_reuses_passages_across_revisions_without_reusing_another_model(self):
        first = [{"doc": "a.txt", "text": "A"}, {"doc": "b.txt", "text": "B"}]
        revised = [{"doc": "b.txt", "text": "B"}, {"doc": "c.txt", "text": "C"},
                   {"doc": "copied.txt", "text": "C"}]
        encoder = Mock(side_effect=lambda texts, kind: np.tile([[1.0, 0.0]], (len(texts), 1)).astype("float32"))
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_PATH=directory, QDRANT_URL=""
        ):
            original = qdrant_index.QdrantIndex(first, ["A", "B"], encoder, configuration=TEST_CONFIGURATION)
            original.close()
            index = qdrant_index.QdrantIndex(revised, ["B", "C", "C"], encoder, configuration=TEST_CONFIGURATION)
            try:
                self.assertNotEqual(index.collection, original.collection)
                self.assertEqual(index.client.count(index.collection).count, 3)
                self.assertEqual(len(index.search([1.0, 0.0], [0, 1, 2], 3)), 3)
            finally:
                index.close()
            other = qdrant_index.QdrantIndex(revised, ["B", "C", "C"], encoder,
                                             configuration=dict(TEST_CONFIGURATION, model_repository="second-model"))
            other.close()
        self.assertEqual([call.args[0] for call in encoder.call_args_list], [["A", "B"], ["C"], ["B", "C"]])

    def test_qdrant_resumes_partial_collection_after_interrupted_upload(self):
        chunks = [{"doc": "a.txt", "text": "A"}, {"doc": "b.txt", "text": "B"}]
        encoder = Mock(side_effect=lambda texts, kind: np.tile([[1.0, 0.0]], (len(texts), 1)).astype("float32"))
        original_upsert = qdrant_index.QdrantClient.upsert
        writes = []

        def interrupt_second_upload(client, collection, points, **kwargs):
            writes.append(points[0].id)
            if len(writes) == 2:
                raise RuntimeError("interrupted upload")
            return original_upsert(client, collection, points, **kwargs)

        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_PATH=directory, QDRANT_URL="", BATCH_SIZE=1
        ):
            with patch.object(qdrant_index.QdrantClient, "upsert", interrupt_second_upload):
                with self.assertRaisesRegex(RuntimeError, "interrupted upload"):
                    qdrant_index.QdrantIndex(chunks, ["A", "B"], encoder, configuration=TEST_CONFIGURATION)
            resumed = qdrant_index.QdrantIndex(chunks, ["A", "B"], encoder, configuration=TEST_CONFIGURATION)
            try:
                self.assertEqual(resumed.client.count(resumed.collection).count, 2)
            finally:
                resumed.close()
        self.assertEqual([call.args[0] for call in encoder.call_args_list], [["A", "B"], ["B"]])

    def test_qdrant_fingerprints_configuration_and_keeps_previous_collections(self):
        chunks = [{"doc": "law.txt", "text": "A"}]
        config = {**TEST_CONFIGURATION, "model_revision": "model-a", "tokenizer_revision": "tokenizer-a",
                  "max_input_tokens": 512, "prefixes": {"query": "query: ", "passage": "passage: "},
                  "encoding": {"normalize": True, "precision": "float32"}}
        variants = (
            dict(config, model_revision="model-b"),
            dict(config, tokenizer_revision="tokenizer-b"),
            dict(config, dimensions=3),
            dict(config, encoding={"normalize": False, "precision": "float32"}),
            dict(config, max_input_tokens=480),
            dict(config, prefixes={"query": "query: ", "passage": "document: "}),
        )
        encoder = Mock(return_value=np.array([[1.0, 0.0]], dtype="float32"))
        with tempfile.TemporaryDirectory() as directory, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_PATH=directory, QDRANT_URL=""
        ):
            initial = qdrant_index.QdrantIndex(chunks, ["A"], encoder, configuration=config)
            initial.close()
            reordered = dict(reversed(list(config.items())))
            same = qdrant_index.QdrantIndex(chunks, ["A"], encoder, configuration=reordered)
            self.assertEqual(same.collection, initial.collection)
            same.close()
            for variant in variants:
                with self.subTest(variant=variant):
                    encoder.return_value = np.asarray([[1.0] + [0.0] * (variant["dimensions"] - 1)], dtype="float32")
                    new = qdrant_index.QdrantIndex(chunks, ["A"], encoder, configuration=variant)
                    try:
                        self.assertNotEqual(new.collection, initial.collection)
                        self.assertNotEqual(new.embedding_fingerprint, initial.embedding_fingerprint)
                        self.assertTrue(new.client.collection_exists(initial.collection))
                        meta = new.client.get_collection(new.collection).config.metadata
                        self.assertEqual(meta["embedding_fingerprint"], new.embedding_fingerprint)
                        self.assertEqual(meta["embedding_configuration"], variant)
                    finally:
                        new.close()
            with self.assertRaisesRegex(ValueError, "invalid vectors"):
                qdrant_index.QdrantIndex(chunks, ["A"], Mock(return_value=[[1.0]]),
                                         configuration=dict(config, model_revision="invalid-model"))
            old = qdrant_index.QdrantIndex(chunks, ["A"], encoder, configuration=config)
            try:
                self.assertEqual(old.search([1.0, 0.0], [0], 1), [(0, 1.0)])
            finally:
                old.close()
        self.assertEqual(encoder.call_count, 1 + len(variants))

    def test_annotation_only_keeps_vector_collection_but_new_input_changes_it(self):
        chunks = indexed()["chunks"]
        legacy = deepcopy(chunks)
        for hit in legacy:
            for key in documents.APP_METADATA:
                hit["metadata"].pop(key, None)
        collections = []
        with patch.multiple(qdrant_index, QDRANT_PATH="", QDRANT_URL=""):
            for items, contextual in ((legacy, False), (chunks, False), (chunks, True)):
                texts = [documents.embedding_passage_text(item, contextual=contextual) for item in items]
                index = qdrant_index.QdrantIndex(items, texts, lambda values, kind: np.asarray([[1.0, 0.0]] * len(values)),
                                                  configuration={"model_repository": "fixture", "dimensions": 2})
                self.addCleanup(index.close)
                collections.append(index.collection)
        self.assertEqual(collections[0], collections[1])
        self.assertNotEqual(collections[1], collections[2])

    def test_prepared_guard_rejects_an_existing_point_with_incompatible_fingerprint(self):
        chunks = [{"doc": "public.txt", "text": "Text"}]
        configuration = {"dimensions": 2, "model_repository": "synthetic"}
        with TemporaryDirectory() as temp, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_URL="", QDRANT_PATH=str(Path(temp) / "qdrant")
        ):
            with patch.dict("os.environ", {"RAG_REQUIRE_PREPARED_INDEX": "0"}):
                index = qdrant_index.QdrantIndex(chunks, ["Text"], lambda *_a, **_k: [[1, 0]],
                                                 configuration=configuration)
                try:
                    index.client.set_payload(index.collection, {"embedding_fingerprint": "invalid"}, index.point_ids)
                finally:
                    index.close()
            with (patch.dict("os.environ", {"RAG_REQUIRE_PREPARED_INDEX": "1"}),
                  self.assertRaisesRegex(RuntimeError, "Incompatible point")):
                qdrant_index.QdrantIndex(chunks, ["Text"], lambda *_a, **_k: self.fail("Unexpected encoding"),
                                         configuration=configuration)

    def test_prepared_index_guard_never_encodes_and_reuses_validated_index(self):
        chunks = [{"doc": "public.txt", "text": "Text"}]
        settings = {"dimensions": 2, "model_repository": "synthetic"}
        with TemporaryDirectory() as temp, patch.multiple(
            qdrant_index, QDRANT_MODE="local", QDRANT_URL="", QDRANT_PATH=str(Path(temp) / "qdrant")
        ):
            with patch.dict("os.environ", {"RAG_REQUIRE_PREPARED_INDEX": "1"}):
                with self.assertRaisesRegex(RuntimeError, "0/1 validated points"):
                    qdrant_index.QdrantIndex(chunks, ["Text"], self.unexpected_embedding, configuration=settings)
            with patch.dict("os.environ", {"RAG_REQUIRE_PREPARED_INDEX": "0"}):
                qdrant_index.QdrantIndex(chunks, ["Text"], lambda *_args, **_kwargs: [[1, 0]],
                                         configuration=settings).close()
            with patch.dict("os.environ", {"RAG_REQUIRE_PREPARED_INDEX": "1"}):
                qdrant_index.QdrantIndex(chunks, ["Text"], self.unexpected_embedding, configuration=settings).close()

    def unexpected_embedding(self, *_args, **_kwargs):
        self.fail("Prepared-index readiness must not encode vectors")
