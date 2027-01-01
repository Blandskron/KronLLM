"""Trazas con OpenTelemetry, enviadas en OTLP/HTTP con JSON a un colector (T5-03).

Sin contenido: una petición es un tramo con su ruta, alias, destino, estado y número de intentos;
cada intento es un evento. Nunca clave, usuario, organización ni mensajes. El colector va por la
misma salida de red que los proveedores (``core.net``), y que falle no frena nada: los tramos
esperan en una cola de tamaño fijo, se envían aparte, una vez, y lo que no cabe se pierde.

Formato comprobado el 2026-12-30 en https://opentelemetry.io/docs/specs/otlp/ y
https://opentelemetry.io/docs/specs/otel/protocol/exporter/: identificadores en hexadecimal, enums
como enteros, enteros de 64 bits como texto y ``/v1/traces`` tras la dirección base.
"""

import asyncio
import json
import logging
import time
from collections.abc import Mapping, Sequence
from importlib.metadata import PackageNotFoundError, version

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ParentBased
from opentelemetry.trace import Span, SpanKind, StatusCode, Tracer
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from core.net import NetworkError, Outbound, Request, Timeouts, parse

log = logging.getLogger("kronllm.tracing")
PATH = "/v1/traces"
# El colector no debe hacer esperar a nadie, ni al apagar.
TIMEOUTS = Timeouts(connect=2, idle=5)
EXPORT_MS = 5_000
QUEUE = 2_048
# Un aviso por minuto como mucho: con el colector caído, cada lote fallaría.
QUIET = 60.0
_KINDS = {
    SpanKind.INTERNAL: 1,
    SpanKind.SERVER: 2,
    SpanKind.CLIENT: 3,
    SpanKind.PRODUCER: 4,
    SpanKind.CONSUMER: 5,
}
_STATUS = {StatusCode.UNSET: 0, StatusCode.OK: 1, StatusCode.ERROR: 2}


def _version() -> str:
    try:
        return version("kronllm")
    except PackageNotFoundError:
        return "0.0.0"


def _value(value: object) -> object:
    match value:
        case bool():
            return {"boolValue": value}
        case int():
            return {"intValue": str(value)}
        case float():
            return {"doubleValue": value}
        case str():
            return {"stringValue": value}
        case list() | tuple():
            return {"arrayValue": {"values": [_value(item) for item in value]}}
    return {"stringValue": str(value)}


def _attributes(attributes: Mapping[str, object] | None) -> list[object]:
    return [{"key": key, "value": _value(value)} for key, value in (attributes or {}).items()]


def _span(span: ReadableSpan) -> dict[str, object]:
    context = span.get_span_context() or trace.INVALID_SPAN_CONTEXT
    found: dict[str, object] = {
        "traceId": format(context.trace_id, "032x"),
        "spanId": format(context.span_id, "016x"),
        "name": span.name,
        "kind": _KINDS[span.kind],
        "startTimeUnixNano": str(span.start_time or 0),
        "endTimeUnixNano": str(span.end_time or 0),
        "attributes": _attributes(span.attributes),
        "events": [
            {
                "timeUnixNano": str(event.timestamp),
                "name": event.name,
                "attributes": _attributes(event.attributes),
            }
            for event in span.events
        ],
        "status": {"code": _STATUS[span.status.status_code]},
    }
    if span.parent is not None:
        found["parentSpanId"] = format(span.parent.span_id, "016x")
    return found


def encode(spans: Sequence[ReadableSpan], resource: Resource) -> bytes:
    """El cuerpo de OTLP/HTTP con JSON, para un lote de tramos de un mismo proceso."""
    body = {
        "resourceSpans": [
            {
                "resource": {"attributes": _attributes(resource.attributes)},
                "scopeSpans": [
                    {"scope": {"name": "kronllm"}, "spans": [_span(span) for span in spans]}
                ],
            }
        ]
    }
    return json.dumps(body, separators=(",", ":")).encode()


class Exporter(SpanExporter):
    """Envía cada lote una vez desde el hilo del procesador, con su propio bucle y conexiones."""

    def __init__(self, endpoint: str, resource: Resource) -> None:
        address = parse(endpoint.rstrip("/") + PATH)
        self._url = address.url
        # Quien instala eligió el colector: puede estar en su red y sin TLS, como un proveedor
        # declarado en KRONLLM_PRIVATE_PROVIDERS. Solo este.
        self._private = frozenset({address.place})
        self._resource = resource
        self._warned = 0.0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            status = asyncio.run(self._send(encode(spans, self._resource)))
        except NetworkError, OSError, TimeoutError:
            status = None
        if status is not None and 200 <= status < 300:
            return SpanExportResult.SUCCESS
        if time.monotonic() - self._warned > QUIET:
            self._warned = time.monotonic()
            log.warning("el colector de trazas no respondió: %s", status or "sin conexión")
        return SpanExportResult.FAILURE

    async def _send(self, body: bytes) -> int:
        outbound = Outbound(self._private)
        try:
            request = Request("POST", self._url, {"content-type": "application/json"}, body)
            async with outbound.send(request, TIMEOUTS) as reply:
                async for _ in reply.body:
                    pass
                return reply.status
        finally:
            await outbound.aclose()

    def shutdown(self) -> None:
        pass


class Tracing:
    """Sin dirección del colector no hay trazas: el trazador no hace nada y no cuesta."""

    def __init__(self, endpoint: str | None, exporter: SpanExporter | None = None) -> None:
        self._provider: TracerProvider | None = None
        if endpoint is None and exporter is None:
            self.tracer: Tracer = trace.NoOpTracer()
            return
        resource = Resource({"service.name": "kronllm", "service.version": _version()})
        chosen = exporter or Exporter(endpoint or "", resource)
        self._provider = TracerProvider(resource=resource, sampler=ParentBased(ALWAYS_ON))
        processor = BatchSpanProcessor(
            chosen, max_queue_size=QUEUE, export_timeout_millis=EXPORT_MS
        )
        self._provider.add_span_processor(processor)
        self.tracer = self._provider.get_tracer("kronllm")

    @property
    def enabled(self) -> bool:
        return self._provider is not None

    def start(self, name: str, headers: Mapping[str, str]) -> Span:
        """El tramo de una petición, hijo del ``traceparent`` que traiga quien llama."""
        if not self.enabled:
            return trace.INVALID_SPAN
        parent = TraceContextTextMapPropagator().extract(dict(headers))
        return self.tracer.start_span(name, parent, SpanKind.SERVER)

    def close(self) -> None:
        """Envía lo pendiente, con el mismo plazo que un lote, y para."""
        if self._provider is not None:
            self._provider.force_flush(EXPORT_MS)
            self._provider.shutdown()


def attempt(provider: str, model: str, number: int) -> None:
    """Un intento hacia el proveedor, como evento del tramo de la petición en curso."""
    span = trace.get_current_span()
    if span.is_recording():
        span.add_event(
            "kronllm.attempt",
            {"kronllm.provider": provider, "kronllm.model": model, "kronllm.attempt": number},
        )


def failed(kind: str) -> None:
    span = trace.get_current_span()
    if span.is_recording():
        span.add_event("kronllm.attempt_failed", {"kronllm.failure": kind})
