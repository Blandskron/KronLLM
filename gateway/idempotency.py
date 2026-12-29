"""Peticiones repetidas con ``Idempotency-Key`` (T3-05).

De varias con la misma clave, la misma ``Idempotency-Key`` y el mismo cuerpo, solo una llega al
proveedor: las demás esperan y reciben su respuesta, también si fue un stream. Con otro cuerpo, 422.
Se guarda 24 horas, en memoria de cada proceso, hasta 10 000; lo que no cobró nada y se puede
repetir (un 429 o un 503) no se guarda.
"""

import asyncio
import hashlib
import json
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from enum import StrEnum

from fastapi.responses import Response
from starlette.types import Message, Receive, Scope, Send

from protocol.reading import Object

KEEP = 24 * 3600.0
MOST = 10_000
# Como en la propuesta del IETF y en las API que la usan: texto visible, sin espacios raros.
VALID = re.compile(r"[\x21-\x7e]{1,255}")
# Se pueden repetir: el proveedor no cobró nada.
AGAIN = frozenset({429, 503})


class Found(StrEnum):
    NEW = "new"
    RUNNING = "running"
    DONE = "done"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class Kept:
    status: int
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes

    def response(self) -> Response:
        replayed = Response(self.body, self.status)
        replayed.raw_headers = [
            *(item for item in self.headers if item[0] != b"content-length"),
            (b"content-length", str(len(self.body)).encode()),
            (b"idempotent-replayed", b"true"),
        ]
        return replayed


@dataclass
class _Entry:
    fingerprint: str
    expires: float
    done: asyncio.Event = field(default_factory=asyncio.Event)
    kept: Kept | None = None


def fingerprint(body: Object) -> str:
    """El cuerpo, sin importar el orden de los campos ni los espacios."""
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class Idempotency:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: OrderedDict[Hashable, _Entry] = OrderedDict()

    def begin(self, key: Hashable, print_: str) -> tuple[Found, _Entry]:
        now = self._clock()
        self._expire(now)
        entry = self._entries.get(key)
        if entry is None:
            entry = _Entry(print_, now + KEEP)
            self._entries[key] = entry
            while len(self._entries) > MOST:
                self._entries.popitem(last=False)
            return Found.NEW, entry
        if entry.fingerprint != print_:
            return Found.CONFLICT, entry
        return (Found.DONE if entry.kept else Found.RUNNING), entry

    def finish(self, key: Hashable, entry: _Entry, kept: Kept | None) -> None:
        """Con ``None``, se olvida: la siguiente con esa clave vuelve a empezar."""
        if kept is None or kept.status in AGAIN:
            if self._entries.get(key) is entry:
                del self._entries[key]
        else:
            entry.kept = kept
        entry.done.set()

    def _expire(self, now: float) -> None:
        while self._entries:
            key, oldest = next(iter(self._entries.items()))
            if oldest.expires > now:
                break
            del self._entries[key]


class Recording(Response):
    """La respuesta tal cual, y una copia para quien repita. Una copia a medias no se guarda."""

    def __init__(self, inner: Response, finish: Callable[[Kept | None], None]) -> None:
        super().__init__()
        self._inner, self._finish = inner, finish

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        status, headers, parts, ended = 500, (), bytearray(), False

        async def copying(message: Message) -> None:
            nonlocal status, headers, ended
            if message["type"] == "http.response.start":
                status, headers = message["status"], tuple(message.get("headers", ()))
            elif message["type"] == "http.response.body":
                parts.extend(message.get("body", b""))
                ended = ended or not message.get("more_body", False)
            await send(message)

        try:
            await self._inner(scope, receive, copying)
        finally:
            self._finish(Kept(status, headers, bytes(parts)) if ended else None)
