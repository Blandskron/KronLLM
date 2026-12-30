"""Cada petición recibe un identificador propio, deja una línea en el registro y su consumo."""

import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.trace import Span, StatusCode
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.logs import Facts, facts
from gateway.tracing import Tracing
from usage.recorder import Ended, Spent

log = logging.getLogger("kronllm.request")
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
# Un UUID o una traza de W3C. Solo hexadecimal: en algo más amplio cabría una clave.
CORRELATION = re.compile(r"[0-9a-fA-F-]{16,36}")
HEALTH = "/health/"
METRICS = "/metrics"
CLIENT_CLOSED = 499
# Donde la ruta deja, dentro de ``scope``, lo que va sabiendo del consumo.
SPENT = "kronllm.spent"


def _correlation(scope: Scope) -> str | None:
    given = [value for name, value in scope["headers"] if name == b"x-correlation-id"]
    text = given[0].decode("latin-1") if len(given) == 1 else ""
    return text if CORRELATION.fullmatch(text) else None


def _since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def _headers(scope: Scope) -> dict[str, str]:
    """Solo lo que lee W3C Trace Context: lo demás puede llevar una clave."""
    wanted = {b"traceparent", b"tracestate"}
    return {
        name.decode("latin-1"): value.decode("latin-1")
        for name, value in scope["headers"]
        if name in wanted
    }


def _describe(span: Span, about: Facts, spent: Spent | None) -> None:
    route = about.route or "other"
    span.update_name(f"{about.method} {route}")
    span.set_attribute("http.request.method", about.method or "OTHER")
    span.set_attribute("http.route", route)
    span.set_attribute("http.response.status_code", about.status or CLIENT_CLOSED)
    if about.code:
        span.set_attribute("kronllm.code", about.code)
    if spent is not None:
        span.set_attribute("kronllm.kind", spent.kind)
        span.set_attribute("kronllm.alias", spent.alias)
        span.set_attribute("kronllm.provider", spent.provider)
        span.set_attribute("kronllm.model", spent.model)
        span.set_attribute("kronllm.attempts", spent.attempts)
        span.set_attribute("kronllm.stream", spent.stream)
        for name, count in (("input", spent.usage.input), ("output", spent.usage.output)):
            if count is not None:
                span.set_attribute(f"kronllm.tokens.{name}", count)
    if (about.status or 0) >= 500 or about.status == CLIENT_CLOSED:
        span.set_status(StatusCode.ERROR)


class Journal:
    def __init__(
        self,
        app: ASGIApp,
        record: Callable[[Spent, Ended], None],
        observe: Callable[[str | None, int], None] | None = None,
        tracing: Tracing | None = None,
    ) -> None:
        self._app = app
        self._record = record
        self._observe = observe
        self._tracing = tracing or Tracing(None)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        # Siempre nuestro: el que envíe quien llama podría repetirse o imitar el de otro.
        identifier, moment = uuid4(), datetime.now(UTC)
        about = Facts(identifier.hex, _correlation(scope))
        about.method = scope["method"] if scope["method"] in METHODS else "OTHER"
        own = [(b"x-request-id", about.request_id.encode())]
        if about.correlation_id is not None:
            own.append((b"x-correlation-id", about.correlation_id.encode()))

        first: float | None = None

        async def sending(message: Message) -> None:
            nonlocal first
            if message["type"] == "http.response.start":
                about.status, first = message["status"], _since(started)
                message = {**message, "headers": [*message["headers"], *own]}
            await send(message)

        token, started = facts.set(about), time.perf_counter()
        span = self._tracing.start(about.method, _headers(scope))
        try:
            with trace.use_span(span, end_on_exit=False):
                await self._app(scope, receive, sending)
        finally:
            about.route = getattr(scope.get("route"), "path", None)
            about.status = about.status or CLIENT_CLOSED
            about.duration_ms = _since(started)
            if (spent := scope.get(SPENT)) is not None:
                code = about.code or ""
                ended = Ended(identifier, moment, about.status, code, about.duration_ms, first)
                self._record(spent, ended)
            if self._observe is not None:
                self._observe(about.route, about.status)
            if span.is_recording():
                _describe(span, about, scope.get(SPENT))
                span.end()
            # Una sonda o una lectura de métricas que va bien llega cada pocos segundos.
            quiet = (about.route or "").startswith(HEALTH) or about.route == METRICS
            if about.status != 200 or not quiet:
                log.info("petición")
            facts.reset(token)
