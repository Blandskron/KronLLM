"""Cada petición recibe un identificador propio, deja una línea en el registro y su consumo."""

import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.logs import Facts, facts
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


class Journal:
    def __init__(
        self,
        app: ASGIApp,
        record: Callable[[Spent, Ended], None],
        observe: Callable[[str | None, int], None] | None = None,
    ) -> None:
        self._app = app
        self._record = record
        self._observe = observe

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
        try:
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
            # Una sonda o una lectura de métricas que va bien llega cada pocos segundos.
            quiet = (about.route or "").startswith(HEALTH) or about.route == METRICS
            if about.status != 200 or not quiet:
                log.info("petición")
            facts.reset(token)
