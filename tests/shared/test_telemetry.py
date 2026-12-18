"""What the application reports about itself, and what it must never report."""

import json
import logging
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode

from App.shared.infrastructure import telemetry
from tests.telemetry import LOGS, TelemetryCase, everything, total


PARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
SECRET = "Əli Məmmədov, +994 50 123 45 67, postgresql://user:secret@db/claims"


class SwitchTests(unittest.TestCase):
    def test_nothing_is_sent_without_a_collector(self):
        with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": ""}):
            self.assertFalse(telemetry.enabled())
            self.assertFalse(telemetry.configure("api"))
        with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318", "OTEL_SDK_DISABLED": "true"}):
            self.assertFalse(telemetry.enabled())
        with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318", "OTEL_SDK_DISABLED": ""}):
            self.assertTrue(telemetry.enabled())


class SpanTests(TelemetryCase):
    def test_a_span_carries_what_it_was_given_and_nothing_empty(self):
        with telemetry.span("work", kind="client", attributes={"queue": "claims.analysis", "attempt": 2, "missing": None}):
            pass
        span, = self.spans("work")
        self.assertEqual((span.kind, dict(span.attributes), span.status.status_code),
                         (SpanKind.CLIENT, {"queue": "claims.analysis", "attempt": 2}, StatusCode.UNSET))

    def test_a_failure_is_named_by_its_type_and_its_text_is_not_kept(self):
        with self.assertRaises(RuntimeError), telemetry.span("work"):
            raise RuntimeError(SECRET)
        span, = self.spans("work")
        self.assertEqual((span.status.status_code, span.status.description, span.attributes["error.type"], span.events),
                         (StatusCode.ERROR, "RuntimeError", "RuntimeError", ()))
        for private in ("Məmmədov", "994", "secret"):
            self.assertNotIn(private, everything(span))

    def test_a_trace_is_handed_on_as_text_and_continued_from_it(self):
        self.assertIsNone(telemetry.current_trace())
        self.assertIsNone(telemetry.trace_ids())
        with telemetry.span("request") as request:
            carried = telemetry.current_trace()
            self.assertEqual(telemetry.trace_ids()[0], format(request.get_span_context().trace_id, "032x"))
        self.assertRegex(carried, "^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")
        for parent in (carried, carried.encode(), {"traceparent": carried, "x-attempt": 2}):
            with self.subTest(parent=type(parent).__name__), telemetry.span("later", parent=parent) as later:
                self.assertEqual(later.get_span_context().trace_id, request.get_span_context().trace_id)
                self.assertEqual(later.parent.span_id, request.get_span_context().span_id)

    def test_without_a_usable_parent_a_new_trace_starts(self):
        with telemetry.span("around") as around:
            for parent in ("nonsense", "", {}, {"traceparent": 5}):
                with self.subTest(parent=parent), telemetry.span("work", parent=parent) as work:
                    self.assertIsNone(work.parent)
                    self.assertNotEqual(work.get_span_context().trace_id, around.get_span_context().trace_id)
            with telemetry.span("work", root=True) as work:
                self.assertIsNone(work.parent)
            with telemetry.span("inside") as inside:
                self.assertEqual(inside.parent.span_id, around.get_span_context().span_id)

    def test_a_model_call_is_counted_and_timed_without_its_text(self):
        before = total("llm.requests", module="agents", outcome="ok"), total("llm.requests", module="agents", outcome="error")
        with telemetry.model_call("agents", "openrouter", "some/model"):
            pass
        with self.assertRaises(RuntimeError), telemetry.model_call("agents", "openrouter", "some/model"):
            raise RuntimeError(SECRET)
        after = total("llm.requests", module="agents", outcome="ok"), total("llm.requests", module="agents", outcome="error")
        self.assertEqual(after, (before[0] + 1, before[1] + 1))
        self.assertGreaterEqual(total("llm.request.duration", module="agents"), 2)
        ok, failed = self.spans("llm openrouter")
        self.assertEqual(dict(ok.attributes), {"module": "agents", "gen_ai.system": "openrouter", "gen_ai.request.model": "some/model"})
        self.assertNotIn("secret", everything(failed))


class RequestTests(TelemetryCase):
    def setUp(self):
        super().setUp()
        app = FastAPI(telemetry=telemetry.FRAMEWORK)

        @app.post("/claims")
        def claim(description: str, amount: int):
            return {}

        @app.get("/analyses/{analysis_id}")
        def analysis(analysis_id: str):
            return {"trace": telemetry.trace_ids()}

        @app.post("/fail")
        def fail():
            raise HTTPException(503, SECRET)

        @app.get("/crash")
        def crash():
            raise RuntimeError(SECRET)

        @app.get("/livez")
        def alive():
            return {}
        self.client = TestClient(telemetry.traced(app), raise_server_exceptions=False)

    def test_a_request_is_named_by_its_route_and_not_by_what_was_asked(self):
        measured = total("http.server.request.duration", **{"http.route": "/analyses/{analysis_id}"})
        response = self.client.get("/analyses/a-private-id?email=person@example.com", headers={"Authorization": "Bearer token"})
        span, = self.spans("GET /analyses/{analysis_id}")
        self.assertEqual((span.kind, dict(span.attributes)), (SpanKind.SERVER, {
            "http.request.method": "GET", "http.route": "/analyses/{analysis_id}", "http.response.status_code": 200}))
        for private in ("a-private-id", "person@example.com", "token"):
            self.assertNotIn(private, everything(span))
        # The handler ran inside the span, in a worker thread.
        self.assertEqual(response.json()["trace"][0], format(span.context.trace_id, "032x"))
        self.assertEqual(total("http.server.request.duration", **{"http.route": "/analyses/{analysis_id}"}), measured + 1)

    def test_a_trace_that_the_caller_started_is_continued(self):
        self.client.get("/analyses/1", headers={"traceparent": PARENT})
        span, = self.spans("GET /analyses/{analysis_id}")
        self.assertEqual((format(span.context.trace_id, "032x"), format(span.parent.span_id, "016x")),
                         ("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"))

    def test_failures_are_marked_and_counted_by_status_without_their_text(self):
        self.assertEqual(self.client.post("/fail").status_code, 503)
        self.assertEqual(self.client.get("/crash").status_code, 500)
        self.assertEqual(self.client.get("/nowhere/at/all").status_code, 404)
        refused, crashed, missing = self.spans("POST /fail")[0], self.spans("GET /crash")[0], self.spans("GET unmatched")[0]
        self.assertEqual((refused.status.status_code, refused.attributes["http.response.status_code"]), (StatusCode.ERROR, 503))
        self.assertEqual((crashed.status.status_code, crashed.attributes["http.response.status_code"]), (StatusCode.ERROR, 500))
        self.assertEqual((missing.status.status_code, missing.attributes["http.route"]), (StatusCode.UNSET, "unmatched"))
        for span in (refused, crashed, missing):
            self.assertNotIn("secret", everything(span))
            self.assertNotIn("nowhere", everything(span))
        self.assertGreaterEqual(total("http.server.request.duration", **{"http.response.status_code": 503}), 1)

    def test_the_telemetry_of_the_framework_is_off(self):
        """It would report the address with its query, and the values of a request that fails validation."""
        response = self.client.post("/claims?description=Maşınım Bakıda oğurlandı&amount=çox")
        self.assertEqual(response.status_code, 422)
        self.assertEqual([(span.name, span.instrumentation_scope.name) for span in self.spans()],
                         [("POST /claims", "insurance-assistant")])
        self.assertEqual(LOGS.get_finished_logs(), ())
        self.assertNotIn("oğurlandı", everything(self.spans()[0]))

    def test_probes_are_not_traced(self):
        self.assertEqual(self.client.get("/livez").status_code, 200)
        self.assertEqual(self.spans(), [])


class LogTests(TelemetryCase):
    def record(self, message="Something happened", exc_info=None):
        return logging.LogRecord("App.test", logging.WARNING, __file__, 1, message, None, exc_info)

    def test_a_json_line_names_the_trace_it_was_written_in(self):
        formatter = telemetry.JsonFormatter()
        outside = json.loads(formatter.format(self.record()))
        with telemetry.span("work") as work:
            inside = json.loads(formatter.format(self.record()))
        self.assertEqual((outside["level"], outside["logger"], outside["message"]), ("WARNING", "App.test", "Something happened"))
        self.assertNotIn("trace_id", outside)
        self.assertEqual((inside["trace_id"], inside["span_id"]),
                         (format(work.get_span_context().trace_id, "032x"), format(work.get_span_context().span_id, "016x")))

    def test_an_error_in_a_json_line_is_its_type_only(self):
        try:
            raise RuntimeError(SECRET)
        except RuntimeError as exc:
            line = telemetry.JsonFormatter().format(self.record(exc_info=(type(exc), exc, exc.__traceback__)))
        self.assertEqual(json.loads(line)["error"], "RuntimeError")
        self.assertNotIn("secret", line)

    def test_exported_log_lines_carry_their_trace(self):
        handler = telemetry.ExportedLogs()
        with telemetry.span("work") as work:
            handler.emit(self.record())
        handler.emit(logging.LogRecord("opentelemetry.exporter", logging.ERROR, __file__, 1, "Failed to export", None, None))
        exported, = LOGS.get_finished_logs()
        record = exported.log_record
        self.assertEqual((record.body, record.severity_text, dict(record.attributes)),
                         ("Something happened", "WARNING", {"logger": "App.test"}))
        self.assertEqual(record.trace_id, work.get_span_context().trace_id)


if __name__ == "__main__":
    unittest.main()
