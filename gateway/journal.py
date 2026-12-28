"""Cada petición recibe un identificador propio y deja una línea en el registro."""

import logging
import re
import time
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.logs import Facts, facts

log = logging.getLogger("kronllm.request")
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
# Un UUID o una traza de W3C. Solo hexadecimal: en algo más amplio cabría una clave.
CORRELATION = re.compile(r"[0-9a-fA-F-]{16,36}")
HEALTH = "/health/"
CLIENT_CLOSED = 499


def _correlation(scope: Scope) -> str | None:
    given = [value for name, value in scope["headers"] if name == b"x-correlation-id"]
    text = given[0].decode("latin-1") if len(given) == 1 else ""
    return text if CORRELATION.fullmatch(text) else None


class Journal:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        # Siempre nuestro: el que envíe quien llama podría repetirse o imitar el de otro.
        about = Facts(uuid4().hex, _correlation(scope))
        about.method = scope["method"] if scope["method"] in METHODS else "OTHER"
        own = [(b"x-request-id", about.request_id.encode())]
        if about.correlation_id is not None:
            own.append((b"x-correlation-id", about.correlation_id.encode()))

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                about.status = message["status"]
                message = {**message, "headers": [*message["headers"], *own]}
            await send(message)

        token, started = facts.set(about), time.perf_counter()
        try:
            await self._app(scope, receive, sending)
        finally:
            about.route = getattr(scope.get("route"), "path", None)
            about.status = about.status or CLIENT_CLOSED
            about.duration_ms = round((time.perf_counter() - started) * 1000, 1)
            # Una sonda que va bien llega cada pocos segundos y no dice nada.
            if about.status != 200 or not (about.route or "").startswith(HEALTH):
                log.info("petición")
            facts.reset(token)
