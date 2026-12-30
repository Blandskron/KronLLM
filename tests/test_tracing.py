"""T5-03: trazas con OpenTelemetry, sin contenido, y un colector caído que no frena nada."""

import time
from pathlib import Path

import pytest
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from serving import CREDENTIAL, PROMPT, Serve, a_server, an_instance, question  # noqa: F401
from upstream import Upstream, chat, error

from core.settings import ConfigurationError, load
from gateway.tracing import Exporter, Tracing

PARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
RESOURCE = Resource({"service.name": "kronllm"})


def _finished(memory: InMemorySpanExporter, traces: Tracing) -> list[object]:
    traces.close()
    return list(memory.get_finished_spans())


def test_without_a_collector_nothing_is_traced() -> None:
    traces = Tracing(None)
    assert not traces.enabled
    span = traces.start("GET", {"traceparent": PARENT})
    assert not span.is_recording()
    traces.close()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_request_is_one_span_with_its_attempts_and_nothing_private(
    serve: Serve, upstream: Upstream
) -> None:
    memory = InMemorySpanExporter()
    traces = Tracing(None, memory)
    client = serve(traces=traces)
    upstream.reply(error(503))
    upstream.always(chat())
    answer = client.send("POST", "/v1/chat/completions", question(), traceparent=PARENT)
    assert answer.status == 200
    for _ in range(50):
        if memory.get_finished_spans():
            break
        time.sleep(0.05)
    spans = _finished(memory, traces)
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "POST /v1/chat/completions"  # type: ignore[attr-defined]
    context = span.get_span_context()  # type: ignore[attr-defined]
    assert format(context.trace_id, "032x") == PARENT.split("-")[1]
    assert format(span.parent.span_id, "016x") == PARENT.split("-")[2]  # type: ignore[attr-defined]
    attributes = dict(span.attributes)  # type: ignore[attr-defined]
    assert attributes["kronllm.alias"] == "asistente"
    assert attributes["kronllm.attempts"] == 2
    assert attributes["http.response.status_code"] == 200
    events = [event.name for event in span.events]  # type: ignore[attr-defined]
    assert events == ["kronllm.attempt", "kronllm.attempt_failed", "kronllm.attempt"]
    written = repr(span.to_json())  # type: ignore[attr-defined]
    for private in (client.key, client.key[:12], CREDENTIAL, PROMPT):
        assert private not in written
    # Hacia el proveedor no se propaga la traza.
    assert all("traceparent" not in request.headers for request in upstream.requests)


def test_the_collector_gets_otlp_json(upstream: Upstream) -> None:
    memory = InMemorySpanExporter()
    traces = Tracing(None, memory)
    with traces.tracer.start_as_current_span("x", attributes={"n": 3, "ok": True, "r": 0.5}):
        pass
    spans = _finished(memory, traces)
    upstream.always(chat())
    exporter = Exporter(f"{upstream.url}/", RESOURCE)
    assert exporter.export(spans) is SpanExportResult.SUCCESS  # type: ignore[arg-type]
    sent = upstream.requests[-1]
    assert (sent.method, sent.path) == ("POST", "/v1/traces")
    assert sent.headers["content-type"] == "application/json"
    span = sent.json()["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert len(span["traceId"]) == 32
    assert len(span["spanId"]) == 16
    assert span["kind"] == 1
    assert isinstance(span["startTimeUnixNano"], str)
    values = {item["key"]: item["value"] for item in span["attributes"]}
    assert values == {
        "n": {"intValue": "3"},
        "ok": {"boolValue": True},
        "r": {"doubleValue": 0.5},
    }


def test_a_dead_collector_slows_nothing() -> None:
    memory = InMemorySpanExporter()
    traces = Tracing(None, memory)
    with traces.tracer.start_as_current_span("x"):
        pass
    spans = _finished(memory, traces)
    exporter = Exporter("http://127.0.0.1:1", RESOURCE)
    started = time.monotonic()
    assert exporter.export(spans) is SpanExportResult.FAILURE  # type: ignore[arg-type]
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(
    "value",
    ["collector:4318", "ftp://x", "http://u:p@x:4318", "http://x:99999", "http://x/?a=1"],
)
def test_the_collector_address_is_checked(tmp_path: Path, value: str) -> None:
    environment = {"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_OTLP_ENDPOINT": value}
    with pytest.raises(ConfigurationError, match="KRONLLM_OTLP_ENDPOINT"):
        load(environment)
    good = {**environment, "KRONLLM_OTLP_ENDPOINT": "http://otel:4318/"}
    assert load(good).otlp_endpoint == "http://otel:4318"
