"""Proveedor simulado: un servidor HTTP real que falla cuando y como se le pide.

Las pruebas preparan respuestas con ``reply`` y miran lo que llegó en ``requests``. Solo usa la
biblioteca estándar para controlar los bytes exactos, también cuando la conexión se corta.
**No prueba que un proveedor real se comporte así**: para eso están las respuestas grabadas y
las llamadas reales.
"""

import json
import ssl
import sys
import threading
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import repeat
from socket import SHUT_RDWR
from typing import Any

JSON = {"Content-Type": "application/json"}
SSE = {"Content-Type": "text/event-stream"}


@dataclass(frozen=True)
class Reply:
    """Una respuesta. Con ``chunks`` se envía por partes; con ``body``, de una vez."""

    status: int = 200
    headers: Mapping[str, str] = field(default_factory=lambda: JSON)
    body: bytes = b""
    chunks: Iterable[bytes] | None = None
    delay: float = 0  # segundos antes de responder
    pause: float = 0  # segundos antes de cada parte
    cut: bool = False  # cierra la conexión sin terminar la respuesta


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    headers: Mapping[str, str]
    body: bytes
    port: int = 0  # de quien llama: el mismo si se reutiliza la conexión

    def json(self) -> Any:
        return json.loads(self.body)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode()


def event(value: object) -> bytes:
    return b"data: " + _json(value) + b"\n\n"


USAGE = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}


def chat(text: str = "Hola, mundo") -> Reply:
    """Chat Completions sin streaming."""
    message = {"role": "assistant", "content": text}
    choice = {"index": 0, "message": message, "finish_reason": "stop"}
    done = {"id": "sim-1", "object": "chat.completion", "created": 0, "model": "simulado"}
    return Reply(body=_json({**done, "choices": [choice], "usage": USAGE}))


CALLS = [("call_1", "get_weather", '{"location":"París"}'), ("call_2", "get_time", "{}")]


def _called(name: str, arguments: str) -> dict[str, str]:
    return {"name": name, "arguments": arguments}


def tool_calls() -> Reply:
    """Dos llamadas a herramientas, sin streaming."""
    calls = [
        {"id": id, "type": "function", "function": _called(name, arguments)}
        for id, name, arguments in CALLS
    ]
    message = {"role": "assistant", "content": None, "tool_calls": calls}
    choice = {"index": 0, "message": message, "finish_reason": "tool_calls"}
    done = {"id": "sim-1", "object": "chat.completion", "created": 0, "model": "simulado"}
    return Reply(body=_json({**done, "choices": [choice], "usage": USAGE}))


def tool_calls_stream() -> Reply:
    """Las mismas, con los argumentos partidos."""
    parts = []
    for index, (id, name, arguments) in enumerate(CALLS):
        opened = {"index": index, "id": id, "type": "function", "function": _called(name, "")}
        parts.append(_delta({"tool_calls": [opened]}))
        for piece in (arguments[:1], arguments[1:]):
            grown = {"index": index, "function": {"arguments": piece}}
            parts.append(_delta({"tool_calls": [grown]}))
    usage = event({"id": "sim-1", "object": "chat.completion.chunk", "choices": [], "usage": USAGE})
    ended = [_delta({}, "tool_calls"), usage, b"data: [DONE]\n\n"]
    return Reply(headers=SSE, chunks=[*parts, *ended])


def embeddings(*vectors: object) -> Reply:
    """Un vector por texto: una lista de números o su base64."""
    data = [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)]
    usage = {"prompt_tokens": 7, "total_tokens": 7}
    return Reply(body=_json({"object": "list", "model": "simulado", "data": data, "usage": usage}))


def _delta(delta: Mapping[str, object], finish: str | None = None) -> bytes:
    base = {"id": "sim-1", "object": "chat.completion.chunk", "created": 0, "model": "simulado"}
    return event({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


def chat_stream(*words: str) -> Reply:
    """Chat Completions con streaming, consumo incluido."""
    parts = [_delta({"content": word}) for word in words or ("Hola", ", mundo")]
    usage = event({"id": "sim-1", "object": "chat.completion.chunk", "choices": [], "usage": USAGE})
    return Reply(headers=SSE, chunks=[*parts, _delta({}, "stop"), usage, b"data: [DONE]\n\n"])


def cut_stream(*words: str) -> Reply:
    """Un 200 que envía contenido y se corta a mitad."""
    return Reply(headers=SSE, chunks=[_delta({"content": word}) for word in words], cut=True)


def endless_stream(size: int = 65536) -> Reply:
    """No termina nunca: solo para cuando quien lee se desconecta."""
    return Reply(headers=SSE, chunks=repeat(_delta({"content": "x" * size})))


def error(status: int, code: str = "simulado", **headers: str) -> Reply:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return Reply(status, {**JSON, **named}, _json({"error": {"message": "Fallo", "code": code}}))


def rate_limited(retry_after: int = 1) -> Reply:
    return error(429, "rate_limit_exceeded", Retry_After=str(retry_after))


def redirect(location: str) -> Reply:
    return Reply(307, {"Location": location})


def slow(reply: Reply, *, delay: float = 0, pause: float = 0) -> Reply:
    return replace(reply, delay=delay, pause=pause)


UNPREPARED = error(500, "sin_respuesta_preparada")


class Upstream:
    """Lo que ve la prueba: respuestas por preparar y peticiones recibidas."""

    def __init__(self, port: int, scheme: str = "http") -> None:
        self.port = port
        self.url = f"{scheme}://127.0.0.1:{port}"
        self.requests: list[Request] = []
        self.disconnected = threading.Event()  # quien leía se fue antes del final
        self.closing = threading.Event()
        self._replies: deque[Reply] = deque()
        self._default = UNPREPARED
        self._lock = threading.Lock()

    def reply(self, *replies: Reply) -> None:
        """Respuestas en orden, una por petición."""
        with self._lock:
            self._replies.extend(replies)

    def always(self, reply: Reply) -> None:
        """La respuesta cuando no queda ninguna en la cola."""
        self._default = reply

    def receive(self, request: Request) -> Reply:
        with self._lock:
            self.requests.append(request)
            return self._replies.popleft() if self._replies else self._default


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256
    upstream: Upstream

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Que quien lee se vaya también al vaciar el búfer no es un fallo del simulador."""
        if isinstance(sys.exception(), ConnectionError):
            self.upstream.disconnected.set()
        else:
            super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Sin esto, Windows retiene 0,2 s lo que se escribe en dos veces.
    disable_nagle_algorithm = True
    server: _Server

    def log_message(self, format: str, *args: object) -> None:
        """Sin ruido en las pruebas."""

    def _serve(self) -> None:
        upstream = self.server.upstream
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        headers = {name.lower(): value for name, value in self.headers.items()}
        reply = upstream.receive(
            Request(self.command, self.path, headers, body, self.client_address[1])
        )
        try:
            self._send(reply, upstream.closing)
        except ConnectionError:
            upstream.disconnected.set()
            self.close_connection = True

    do_GET = do_POST = _serve

    def _send(self, reply: Reply, closing: threading.Event) -> None:
        closing.wait(reply.delay)
        self.send_response(reply.status)
        for name, value in reply.headers.items():
            self.send_header(name, value)
        if reply.chunks is None:
            # Con ``cut`` se anuncia más de lo que se envía.
            self.send_header("Content-Length", str(len(reply.body) + reply.cut))
            self.end_headers()
            self.wfile.write(reply.body)
        else:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for chunk in reply.chunks:
                if closing.wait(reply.pause):
                    break
                if chunk:  # en HTTP, un trozo vacío significa «fin»
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
            if not reply.cut:
                self.wfile.write(b"0\r\n\r\n")
        if reply.cut:
            self.close_connection = True
            self.connection.shutdown(SHUT_RDWR)


@contextmanager
def running(tls: ssl.SSLContext | None = None, port: int = 0) -> Iterator[Upstream]:
    """En un puerto libre, salvo que se diga cuál."""
    with _Server(("127.0.0.1", port), _Handler) as server:
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        scheme = "https" if tls else "http"
        server.upstream = upstream = Upstream(server.server_address[1], scheme)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield upstream
        finally:
            upstream.closing.set()
            server.shutdown()
            thread.join()
