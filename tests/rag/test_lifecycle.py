"""Startup, shutdown and several applications in one process."""

import os
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from App.bootstrap import create_app
from App.modules.rag import module as rag
from App.modules.users import module as users


class FakeRetriever:
    def __init__(self, events, passages=1):
        self.events = events
        self.chunks = [{"doc": "law.pdf", "text": "Maddə"}] * passages
        self.documents = []
        self.close_error = None

    def search(self, *_args, **_kwargs):
        return [], 0.0

    def lookup_article(self, *_args):
        return []

    def close(self):
        if self.close_error:
            raise self.close_error
        self.events.append("retriever closed")


class ApplicationCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"DATABASE_URL": "postgresql://user:secret@localhost/accounts",
                                                  "LEGAL_VERIFIED_RELEASE": "0"}))
        self.events = []
        self.cache = Mock()
        self.cache.close.side_effect = lambda: self.events.append("cache closed")
        self.open_cache = self.enterContext(patch.object(rag, "open_cache", return_value=self.cache))
        self.open_retriever = self.enterContext(patch.object(
            rag.text_retriever, "TextRetriever", side_effect=lambda **_: FakeRetriever(self.events)))

    def provider(self, app):
        return app.state.question_answering.current_retriever


class LifecycleTests(ApplicationCase):
    def test_retriever_is_open_only_between_startup_and_shutdown(self):
        app = create_app()
        self.open_retriever.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "not open"):
            self.provider(app)()
        with TestClient(app) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertIsInstance(self.provider(app)(), FakeRetriever)
            self.assertIs(self.open_retriever.call_args.kwargs["score_cache"], self.cache)
            self.assertIs(self.open_retriever.call_args.kwargs["terminology"], app.state.question_answering.terminology)
        self.assertEqual(self.events, ["retriever closed", "cache closed"])
        with self.assertRaisesRegex(RuntimeError, "not open"):
            self.provider(app)()

    def test_an_application_can_start_again(self):
        app = create_app()
        for _ in range(2):
            with TestClient(app):
                self.provider(app)()
        self.assertEqual(self.events, ["retriever closed", "cache closed"] * 2)

    def test_cache_is_closed_when_the_retriever_does_not_open(self):
        self.open_retriever.side_effect = RuntimeError("index not ready")
        app = create_app()
        with self.assertRaisesRegex(RuntimeError, "index not ready"), TestClient(app):
            self.fail("The application started without a retriever")
        self.assertEqual(self.events, ["cache closed"])
        with self.assertRaisesRegex(RuntimeError, "not open"):
            self.provider(app)()

    def test_cache_is_closed_when_the_retriever_does_not_close(self):
        app = create_app()
        with self.assertRaisesRegex(RuntimeError, "connection lost"), TestClient(app):
            self.provider(app)().close_error = RuntimeError("connection lost")
        self.assertEqual(self.events, ["cache closed"])
        with self.assertRaisesRegex(RuntimeError, "not open"):
            self.provider(app)()

    def test_resources_are_closed_when_the_application_fails_while_running(self):
        with self.assertRaisesRegex(ValueError, "stopped"), TestClient(create_app()):
            raise ValueError("stopped")
        self.assertEqual(self.events, ["retriever closed", "cache closed"])

    def test_startup_works_without_a_cache(self):
        self.open_cache.return_value = None
        with TestClient(create_app()) as client:
            self.assertEqual(client.get("/health").status_code, 200)
        self.assertEqual(self.events, ["retriever closed"])

    def test_an_instance_is_alive_whatever_else_is_broken(self):
        with patch.object(users.database, "ready", side_effect=AssertionError("not asked")), TestClient(create_app()) as client:
            self.provider(client.app)().chunks = None  # the index is unusable
            response = client.get("/livez")
        self.assertEqual((response.status_code, response.json()), (200, {"status": "alive"}))

    def test_an_instance_with_its_index_and_its_database_is_ready(self):
        with patch.object(users.database, "ready", return_value=True), TestClient(create_app()) as client:
            response = client.get("/readyz")
        self.assertEqual((response.status_code, response.json()),
                         (200, {"status": "ready", "checks": {"index": "ok", "database": "ok"}}))

    def test_without_the_database_an_instance_still_takes_questions(self):
        """Search and answers need no database. Turning away would take every instance out at the same moment."""
        with patch.object(users.database, "ready", return_value=False), TestClient(create_app()) as client:
            response = client.get("/readyz")
            self.assertEqual(client.get("/health").status_code, 200)
        self.assertEqual((response.status_code, response.json()),
                         (200, {"status": "degraded", "checks": {"index": "ok", "database": "unavailable"}}))

    def test_without_its_index_an_instance_takes_no_requests(self):
        with patch.object(users.database, "ready", return_value=True), TestClient(create_app()) as client:
            self.provider(client.app)().chunks = None
            response = client.get("/readyz")
        self.assertEqual((response.status_code, response.json()),
                         (503, {"status": "not_ready", "checks": {"index": "unavailable", "database": "ok"}}))

    def test_the_probes_tell_nothing_about_the_installation(self):
        with patch.object(users.database, "ready", return_value=False), TestClient(create_app()) as client:
            text = client.get("/readyz").text + client.get("/livez").text
            documented = client.get("/openapi.json").json()["paths"]
        self.assertNotIn("secret", text)
        self.assertNotIn("localhost", text)
        self.assertFalse({"/livez", "/readyz"} & set(documented))

    def test_missing_settings_stop_startup_before_anything_opens(self):
        with patch.dict(os.environ, {"DATABASE_URL": ""}), self.assertRaises(ValueError), TestClient(create_app()):
            self.fail("The application started without a database")
        self.open_cache.assert_not_called()
        self.open_retriever.assert_not_called()

    def test_incomplete_release_configuration_stops_startup_before_anything_opens(self):
        with (patch.dict(os.environ, {"LEGAL_VERIFIED_RELEASE": "1"}),
              patch.object(rag.catalogs, "verified_release", return_value=({}, {})),
              self.assertRaisesRegex(RuntimeError, "incomplete"), TestClient(create_app())):
            self.fail("The application started without its release configuration")
        self.open_cache.assert_not_called()
        self.open_retriever.assert_not_called()


class SeveralApplicationsTests(ApplicationCase):
    def test_applications_keep_their_own_retriever_and_cache(self):
        caches = [Mock(), Mock()]
        self.open_cache.side_effect = caches
        self.open_retriever.side_effect = [FakeRetriever(self.events, passages=2), FakeRetriever(self.events, passages=5)]
        first, second = create_app(), create_app()
        with TestClient(first) as one:
            with TestClient(second) as two:
                self.assertIsNot(self.provider(first)(), self.provider(second)())
                self.assertEqual([len(self.provider(app)().chunks) for app in (first, second)], [2, 5])
                for client in (one, two):
                    self.assertEqual(client.post("/search", json={"question": "Sığorta ödənişi nədir?"}).status_code, 200)
            # Stopping the second application must leave the first one working.
            caches[0].close.assert_not_called()
            caches[1].close.assert_called_once_with()
            self.assertEqual(len(self.provider(first)().chunks), 2)
            self.assertEqual(one.post("/search", json={"question": "Sığorta ödənişi nədir?"}).status_code, 200)
        caches[0].close.assert_called_once_with()

    def test_applications_share_no_mutable_objects(self):
        first, second = (create_app().state.question_answering for _ in range(2))
        for name in ("options", "terminology", "templates", "query_planner", "legal_answers", "text_answers",
                     "request_tracer", "gate", "ask_use_case", "current_retriever"):
            with self.subTest(name=name):
                self.assertIsNot(getattr(first, name), getattr(second, name))

    def test_one_failed_startup_does_not_affect_a_running_application(self):
        running, failing = create_app(), create_app()
        with TestClient(running) as client:
            self.open_retriever.side_effect = RuntimeError("index not ready")
            with self.assertRaises(RuntimeError), TestClient(failing):
                self.fail("The second application started")
            self.assertEqual(client.post("/search", json={"question": "Sığorta ödənişi nədir?"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
