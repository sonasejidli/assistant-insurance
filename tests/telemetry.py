"""OpenTelemetry that keeps everything in memory, so tests can read what the application reported.

A process can set its providers once. The first test that needs them installs them, and they stay for the other tests.
"""

import unittest

from opentelemetry import metrics, trace
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


SPANS, METRICS, LOGS = InMemorySpanExporter(), InMemoryMetricReader(), InMemoryLogRecordExporter()
installed = False


def install():
    global installed
    if installed:
        return
    spans = TracerProvider()
    spans.add_span_processor(SimpleSpanProcessor(SPANS))
    trace.set_tracer_provider(spans)
    metrics.set_meter_provider(MeterProvider(metric_readers=[METRICS]))
    records = LoggerProvider()
    records.add_log_record_processor(SimpleLogRecordProcessor(LOGS))
    set_logger_provider(records)
    installed = True


def points(name):
    """Every data point of a metric reported so far, as (attributes, point)."""
    data = METRICS.get_metrics_data()
    return [(dict(point.attributes), point)
            for resource in (data.resource_metrics if data else ()) for scope in resource.scope_metrics
            for metric in scope.metrics if metric.name == name for point in metric.data.data_points]


def total(name, **attributes):
    """The sum of a counter or gauge, or the number of measurements of a histogram, over the matching points."""
    return sum(getattr(point, "value", None) if hasattr(point, "value") else point.count
               for found, point in points(name) if attributes.items() <= found.items())


def everything(span):
    """All text a span carries, to check what must not be in it."""
    events = [(event.name, dict(event.attributes or {})) for event in span.events]
    return f"{span.name} {dict(span.attributes or {})} {span.status.description} {events}"


class TelemetryCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        install()
        SPANS.clear()
        LOGS.clear()

    def spans(self, name=None):
        return [span for span in SPANS.get_finished_spans() if name is None or span.name == name]
