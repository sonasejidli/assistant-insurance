import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from App.modules.rag.infrastructure.telemetry import langchain, langfuse_export


class TelemetryTests(unittest.TestCase):
    def test_tracing_is_disabled_by_default_and_without_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(langchain.tracing_config(), {})
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "true"}, clear=True):
            self.assertEqual(langchain.tracing_config(), {})

    def test_langfuse_exports_metadata_without_raw_callbacks(self):
        client = Mock()
        fake_module = SimpleNamespace(get_client=Mock(return_value=client))
        environment = {"LANGFUSE_TRACING_ENABLED": "true", "LANGFUSE_PUBLIC_KEY": "public", "LANGFUSE_SECRET_KEY": "secret"}
        with patch.dict(os.environ, environment, clear=True), patch.dict(sys.modules, {"langfuse": fake_module}):
            self.assertEqual(langchain.tracing_config(), {})
            langfuse_export.export_trace({"route": "ask", "request_id": "test", "stages": [{"stage": "bm25", "latency_ms": 2}]})
        client.start_observation.assert_called_once_with(name="ask", metadata={"route": "ask", "request_id": "test"})
        # The SDK has no default type for nested observations.
        client.start_observation.return_value.start_observation.assert_called_once_with(
            as_type="span", name="bm25", metadata={"latency_ms": 2})
