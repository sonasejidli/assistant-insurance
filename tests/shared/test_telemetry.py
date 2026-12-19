"""What the application reports about itself, and what it must never report."""

import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen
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
        with self.assertNoLogs("App.access"):
            self.assertEqual(self.client.get("/livez").status_code, 200)
        self.assertEqual(self.spans(), [])

    def test_the_log_line_of_a_request_names_its_route_and_nothing_that_was_sent(self):
        with self.assertLogs("App.access", logging.INFO) as written:
            self.client.get("/analyses/a-private-id?email=person@example.com", headers={"Authorization": "Bearer token"})
            self.client.post("/claims?description=Maşınım Bakıda oğurlandı&amount=çox")
            self.client.get("/nowhere/at/all?next=/claims")
            self.client.get("/crash")
        lines = [record.getMessage() for record in written.records]
        for line, expected in zip(lines, (r"GET /analyses/\{analysis_id\} 200 \d+ ms", r"POST /claims 422 \d+ ms",
                                          r"GET unmatched 404 \d+ ms", r"GET /crash 500 \d+ ms"), strict=True):
            self.assertRegex(line, f"^{expected}$")
        for private in ("a-private-id", "person@example.com", "token", "oğurlandı", "nowhere", "next", "?", "secret", "testclient"):
            self.assertNotIn(private, " ".join(lines))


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

    def test_the_request_log_of_the_server_is_switched_off(self):
        """It writes the address with its query string, and the address of the caller."""
        root, server, requests = logging.getLogger(), logging.getLogger("uvicorn"), logging.getLogger("uvicorn.access")
        before = [(logger, logger.handlers[:], logger.propagate, logger.level) for logger in (root, server, requests)]
        try:
            for name in ("text", "json"):
                server.handlers, requests.handlers = [logging.NullHandler()], [logging.NullHandler()]
                server.propagate = requests.propagate = False
                with self.subTest(format=name), patch.dict(os.environ, {"LOG_FORMAT": name}):
                    telemetry.configure_logging()
                    self.assertFalse(requests.hasHandlers())  # what the server asks before it writes a line
                    # In JSON, an error that the server reports is written by the formatter that keeps its type only.
                    self.assertEqual((server.handlers, server.propagate),
                                     ([], True) if name == "json" else ([server.handlers[0]], False))
        finally:
            for logger, handlers, propagate, level in before:
                logger.handlers, logger.propagate = handlers, propagate
                logger.setLevel(level)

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


class ServerTests(unittest.TestCase):
    """A real server, because its own logging is set up before the application is loaded."""

    def served(self, log_format):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "tests.shared.served_app:app", "--port", str(port)],
            cwd=Path(__file__).resolve().parents[2], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            env={**os.environ, "LOG_FORMAT": log_format, "OTEL_EXPORTER_OTLP_ENDPOINT": "", "PYTHONUNBUFFERED": "1"})
        try:
            for attempt in range(150):  # until it listens
                try:
                    urlopen(f"http://127.0.0.1:{port}/livez", timeout=5).close()
                    break
                except OSError:
                    if server.poll() is not None or attempt == 149:
                        raise
                    time.sleep(0.2)
            # Each once. A request that is sent again would be written twice.
            for path in ("/items/a-private-id?email=person@example.com&next=/claims", "/crash?word=searched"):
                try:
                    urlopen(f"http://127.0.0.1:{port}{path}", timeout=60).close()
                except HTTPError:
                    pass  # the answer of /crash
        finally:
            server.terminate()
            output = server.communicate(timeout=30)[0]
        return output

    def test_no_line_of_a_running_server_holds_what_was_asked(self):
        for log_format in ("text", "json"):
            with self.subTest(format=log_format):
                output = self.served(log_format)
                self.assertRegex(output, r"GET /items/\{item_id\} 200 \d+ ms")
                self.assertRegex(output, r"GET /crash 500 \d+ ms")
                for private in ("a-private-id", "person@example.com", "next=", "searched", "?", "livez", "127.0.0.1:"):
                    self.assertNotIn(private, output.replace("http://127.0.0.1", ""))
        # Still in JSON from the last round: what the server reports is an object too, and the error is its type only.
        lines = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        self.assertEqual([(line["logger"], line["error"]) for line in lines if line.get("error")], [("uvicorn.error", "RuntimeError")])
        self.assertIn("uvicorn.error", {line["logger"] for line in lines if "error" not in line})
        self.assertNotIn("what a person sent", output)
        self.assertNotIn("Traceback", output)


if __name__ == "__main__":
    unittest.main()
