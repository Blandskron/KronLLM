"""Server-sent events a partir de trozos de bytes cortados por cualquier sitio."""

import re
from collections.abc import Iterable, Iterator
from typing import Protocol

from protocol.events import Event
from protocol.reading import Malformed, Object, as_object, loads

# Un «\r» al final del trozo puede ser la mitad de un «\r\n»: se espera al siguiente.
LINE_END = re.compile(rb"\r\n|\n|\r(?=.)", re.DOTALL)
MAX_EVENT = 16 * 1024 * 1024


class SSEParser:
    """Devuelve el ``data`` de cada evento. Un proveedor sin fin de línea no agota la memoria."""

    def __init__(self, max_event: int = MAX_EVENT) -> None:
        self._buffer = bytearray()
        self._scanned = 0
        self._data: list[bytes] = []
        self._size = 0
        self._max = max_event

    def feed(self, chunk: bytes) -> list[str]:
        self._buffer += chunk
        found, start = [], 0
        position = self._scanned
        while end := LINE_END.search(self._buffer, position):
            line = bytes(self._buffer[start : end.start()])
            start = position = end.end()
            if line:
                self._keep(line)
            elif self._data:
                found.append(self._take())
        del self._buffer[:start]
        self._scanned = max(0, len(self._buffer) - 1)
        if self._size + len(self._buffer) > self._max:
            raise Malformed("stream", "un evento de tamaño razonable")
        return found

    def _keep(self, line: bytes) -> None:
        name, _, value = line.partition(b":")
        if name == b"data":
            self._data.append(value.removeprefix(b" "))
            self._size += len(value)

    def _take(self) -> str:
        data = b"\n".join(self._data)
        self._data, self._size = [], 0
        try:
            return data.decode()
        except UnicodeDecodeError:
            raise Malformed("stream", "UTF-8") from None


class Decoder(Protocol):
    """Traduce los eventos de un protocolo. Uno por respuesta."""

    def feed(self, data: Object) -> list[Event]: ...

    def close(self) -> list[Event]:
        """Fin de la conexión. Lanza ``Interrupted`` si la respuesta no había terminado."""
        ...


class Reader:
    """Bytes a eventos. Uno por respuesta.

    ``[DONE]`` es el final aunque la conexión siga abierta. Quien no lo envía termina al cerrarla.
    """

    def __init__(self, decoder: Decoder) -> None:
        self._parser = SSEParser()
        self._decoder = decoder
        self.done = False

    def feed(self, chunk: bytes) -> Iterator[Event]:
        for data in self._parser.feed(chunk):
            if self.done:
                return
            if data == "[DONE]":
                yield from self.close()
            else:
                yield from self._decoder.feed(as_object(loads(data, "stream"), "stream"))

    def close(self) -> list[Event]:
        if self.done:
            return []
        self.done = True
        return self._decoder.close()


def decode(chunks: Iterable[bytes], decoder: Decoder) -> Iterator[Event]:
    reader = Reader(decoder)
    for chunk in chunks:
        yield from reader.feed(chunk)
    yield from reader.close()
