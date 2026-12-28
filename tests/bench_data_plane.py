# /// script
# requires-python = ">=3.14,<3.15"
# dependencies = [
#     "aiohttp==3.14.5",
#     "django==5.2.20",
#     "fastapi==0.168.4",
#     "httptools==0.9.0",
#     "httpx==0.29.0",
#     "uvicorn==0.58.0",
#     "uvloop==0.24.0",
# ]
# ///
"""T0-05: cuánto cuesta un stream según el framework y el cliente HTTP. Solo Linux.

    uv run --script tests/bench_data_plane.py [medidas] [minutos]

No es una prueba de la suite ni usa un proveedor real. Cada combinación traduce lo mismo con el
código de ``providers`` y ``gateway``; solo cambian el framework y el cliente. ``ninguno`` es
ASGI sin framework: el suelo. ``django con consola`` pasa por el middleware de una consola, como
en el papel ``all``. Proveedor, gateway y carga van en procesos y núcleos físicos
distintos. Antes y después de cada medida se cronometra un trabajo fijo: si el núcleo iba más
lento que en su mejor momento, había carga ajena y la medida se descarta y se repite.
"""

import asyncio
import json
import os
import secrets
import statistics
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable
from functools import partial
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent))

from gateway.chat_completions import StreamEncoder, parse_request
from protocol.reading import as_object, loads, wire
from providers.chat_completions import StreamDecoder, build_request
from providers.sse import SSEParser

STREAMS, TOKENS, INTERVAL, RAMP = 300, 50, 0.1, 1.0
UPSTREAM, GATEWAY = 9001, 9002
TOLERANCE = 1.25
CORES = {"upstream": 4, "gateway": 2, "load": 6, "main": 0}
FRAMEWORKS = ("ninguno", "django", "django con consola", "fastapi")
CLIENTS = ("httpx", "aiohttp")
URL = f"http://127.0.0.1:{UPSTREAM}/v1/chat/completions"
QUESTION = {"model": "alias", "messages": [{"role": "user", "content": "Hola"}], "stream": True}

type Open = Callable[[bytes], AsyncIterator[bytes]]


# --- Proveedor


def _event(delta: dict[str, str], finish: str | None = None) -> bytes:
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    base = {"id": "sim-1", "object": "chat.completion.chunk", "created": 0, "model": "simulado"}
    data = b"data: " + json.dumps({**base, "choices": [choice]}).encode() + b"\n\n"
    return b"%x\r\n%s\r\n" % (len(data), data)


async def upstream() -> None:
    active = 0
    head = (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
    )
    token = _event({"content": "palabra "})
    end = _event({}, "stop") + b"e\r\ndata: [DONE]\n\n\r\n0\r\n\r\n"

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal active
        while True:
            try:
                request = await reader.readuntil(b"\r\n\r\n")
            except asyncio.IncompleteReadError, ConnectionError:
                break
            if request.startswith(b"GET"):
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\n%6d" % active)
                continue
            size = request.lower().partition(b"content-length:")[2].split(b"\r\n")[0]
            await reader.readexactly(int(size))
            active += 1
            try:
                writer.write(head + _event({"role": "assistant", "content": ""}))
                for _ in range(TOKENS):
                    writer.write(token)
                    await asyncio.sleep(INTERVAL)
                    if writer.is_closing():
                        return
                writer.write(end)
            finally:
                active -= 1
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", UPSTREAM, backlog=1024)
    await server.serve_forever()


# --- Gateway: lo común


async def relay(body: bytes, send: Open) -> AsyncIterator[bytes]:
    _, call = parse_request(as_object(loads(body, "body"), "body"))
    request = {**build_request(call.value, "simulado").value, "stream": True}
    parser, decoder, encoder = SSEParser(), StreamDecoder(), StreamEncoder("alias", 0)
    async for chunk in send(wire(request)):
        for data in parser.feed(chunk):
            if data != "[DONE]":
                for event in decoder.feed(as_object(loads(data, "stream"), "stream")):
                    if sent := encoder.feed(event):
                        yield sent
    for event in decoder.close():
        if sent := encoder.feed(event):
            yield sent


HEADERS = {"Content-Type": "application/json"}


def with_httpx() -> Open:
    import httpx  # type: ignore[import-not-found, unused-ignore]

    limits = httpx.Limits(max_connections=1000, max_keepalive_connections=1000)
    client = httpx.AsyncClient(limits=limits, timeout=30, trust_env=False)

    async def send(body: bytes) -> AsyncIterator[bytes]:
        async with client.stream("POST", URL, content=body, headers=HEADERS) as response:
            async for chunk in response.aiter_raw():
                yield chunk

    return send


def with_aiohttp() -> Open:
    import aiohttp  # type: ignore[import-not-found, unused-ignore]

    session: Any = None

    async def send(body: bytes) -> AsyncIterator[bytes]:
        nonlocal session
        if session is None:  # exige un bucle en marcha
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=30)
            connector = aiohttp.TCPConnector(limit=1000)
            session = aiohttp.ClientSession(connector=connector, timeout=timeout)
        async with session.post(URL, data=body, headers=HEADERS) as response:
            async for chunk in response.content.iter_any():
                yield chunk

    return send


# --- Gateway: los frameworks


def ninguno_app(send: Open) -> Any:
    async def app(scope: Any, receive: Any, respond: Any) -> None:
        body, more = b"", True
        while more:
            message = await receive()
            body, more = body + message.get("body", b""), message.get("more_body", False)

        async def stream() -> None:
            headers = [(b"content-type", b"text/event-stream")]
            await respond({"type": "http.response.start", "status": 200, "headers": headers})
            async for part in relay(body, send):
                await respond({"type": "http.response.body", "body": part, "more_body": True})
            await respond({"type": "http.response.body", "body": b""})

        async def gone() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass

        tasks = {asyncio.create_task(stream()), asyncio.create_task(gone())}
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()

    return app


# Lo que Django recomienda para una web con sesión: lo que tendrá la consola.
CONSOLE = (
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
)
APPS = ("contenttypes", "auth", "sessions", "messages")


def django_app(send: Open, *, console: bool = False) -> Any:
    from django.conf import settings  # type: ignore[import-not-found, unused-ignore]
    from django.core.asgi import (  # type: ignore[import-not-found, unused-ignore]
        get_asgi_application,
    )
    from django.http import (  # type: ignore[import-not-found, unused-ignore]
        StreamingHttpResponse,
    )
    from django.urls import path  # type: ignore[import-not-found, unused-ignore]

    async def chat(request: Any) -> Any:
        return StreamingHttpResponse(relay(request.body, send), content_type="text/event-stream")

    chat.csrf_exempt = True  # type: ignore[attr-defined]
    settings.configure(
        ROOT_URLCONF=(path("v1/chat/completions", chat),),
        MIDDLEWARE=CONSOLE if console else (),
        INSTALLED_APPS=[f"django.contrib.{name}" for name in APPS] if console else [],
        ALLOWED_HOSTS=["*"],
        SECRET_KEY=secrets.token_hex(),
    )
    return get_asgi_application()


def fastapi_app(send: Open) -> Any:
    from fastapi import FastAPI, Request  # type: ignore[import-not-found, unused-ignore]
    from fastapi.responses import (  # type: ignore[import-not-found, unused-ignore]
        StreamingResponse,
    )

    async def chat(request: Any) -> Any:
        body = await request.body()
        return StreamingResponse(relay(body, send), media_type="text/event-stream")

    chat.__annotations__ = {"request": Request}
    app = FastAPI()
    app.post("/v1/chat/completions")(chat)
    return app


def gateway(framework: str, client: str) -> None:
    import uvicorn  # type: ignore[import-not-found, unused-ignore]

    send = {"httpx": with_httpx, "aiohttp": with_aiohttp}[client]()
    apps: dict[str, Callable[[Open], Any]] = {
        "ninguno": ninguno_app,
        "django": django_app,
        "django con consola": partial(django_app, console=True),
        "fastapi": fastapi_app,
    }
    options: dict[str, Any] = {"loop": "uvloop", "http": "httptools", "lifespan": "off"}
    app = apps[framework](send)
    uvicorn.run(app, port=GATEWAY, access_log=False, log_level="warning", backlog=1024, **options)


# --- Carga


async def ask(delay: float, *, leave: bool = False) -> float:
    """Segundos hasta la primera palabra. Falla si el stream no llega entero."""
    await asyncio.sleep(delay)
    body = json.dumps(QUESTION).encode()
    head = "POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
    reader, writer = await asyncio.open_connection("127.0.0.1", GATEWAY)
    start = time.perf_counter()
    writer.write(f"{head}Connection: close\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
    received, first = b"", 0.0
    while chunk := await reader.read(65536):
        received += chunk
        if not first and b"palabra" in received:
            first = time.perf_counter() - start
            if leave:
                break
    writer.close()
    if not leave and (received.count(b"palabra") != TOKENS or b"data: [DONE]" not in received):
        raise RuntimeError(f"stream incompleto: {received[:300]!r}")
    return first


async def active() -> int:
    reader, writer = await asyncio.open_connection("127.0.0.1", UPSTREAM)
    writer.write(b"GET / HTTP/1.1\r\n\r\n")
    count = int((await reader.readuntil(b"\r\n\r\n") and await reader.readexactly(6)).decode())
    writer.close()
    return count


async def load(kind: str) -> None:
    if kind == "cancel":
        await asyncio.gather(*(ask(0, leave=True) for _ in range(20)))
        await asyncio.sleep(1)
        print(json.dumps(await active()))
        return
    count = STREAMS if kind == "full" else 20
    first = await asyncio.gather(*(ask(RAMP * i / count) for i in range(count)))
    cuts = statistics.quantiles(first, n=20)
    print(json.dumps({"p50": cuts[9] * 1000, "p95": cuts[18] * 1000}))


# --- Medida


def role(*arguments: str) -> list[str]:
    return [sys.executable, __file__, *arguments]


def pin(name: str) -> None:
    if sys.platform != "linux":
        raise SystemExit("Solo Linux: en otro sistema, dentro de un contenedor con uv")
    os.sched_setaffinity(0, {CORES[name]})


def cpu(pid: int) -> float:
    if sys.platform != "linux":
        raise SystemExit("Solo Linux")
    fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    return (int(fields[11]) + int(fields[12])) / float(os.sysconf("SC_CLK_TCK"))


def spin() -> float:
    """Milisegundos de un trabajo fijo en el núcleo del gateway: sube si algo ajeno lo frena."""
    pin("gateway")
    start = time.perf_counter()
    sum(number * number for number in range(3_000_000))
    lasted = (time.perf_counter() - start) * 1000
    pin("main")
    return lasted


def memory(pid: int, name: str) -> float:
    status = Path(f"/proc/{pid}/status").read_text()
    return int(status.partition(f"{name}:")[2].split()[0]) / 1024


def ready(port: int) -> None:
    import socket

    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"nadie escucha en {port}")


def run_load(kind: str) -> Any:
    return json.loads(subprocess.run(role("load", kind), check=True, stdout=-1).stdout)


def measure(framework: str, client: str) -> dict[str, float]:
    before_ms = spin()
    process = subprocess.Popen(role("gateway", framework, client))
    try:
        ready(GATEWAY)
        idle = memory(process.pid, "VmRSS")
        left = run_load("cancel")
        before, start = cpu(process.pid), time.perf_counter()
        result: dict[str, float] = run_load("full")
        used, lasted = cpu(process.pid) - before, time.perf_counter() - start
        peak = memory(process.pid, "VmHWM")
    finally:
        process.terminate()
        process.wait()
    extra = {
        "cpu_ms": used * 1000 / STREAMS,
        "core": 100 * used / lasted,
        "left": left,
        "spin": max(before_ms, spin()),
    }
    return {**result, **extra, "idle": idle, "kib": (peak - idle) * 1024 / STREAMS}


def main(wanted: int, minutes: float) -> None:
    cells = [(framework, client) for framework in FRAMEWORKS for client in CLIENTS]
    results: dict[tuple[str, str], list[dict[str, float]]] = {cell: [] for cell in cells}
    best, deadline = min(spin() for _ in range(10)), time.monotonic() + minutes * 60

    def valid(cell: tuple[str, str]) -> list[dict[str, float]]:
        return [run for run in results[cell] if run["spin"] <= best * TOLERANCE]

    provider = subprocess.Popen(role("upstream"))
    try:
        ready(UPSTREAM)
        while time.monotonic() < deadline:
            # Primero la que menos medidas válidas tiene: las combinaciones se alternan solas.
            cell = min(cells, key=lambda cell: (len(valid(cell)), len(results[cell])))
            if len(valid(cell)) >= wanted:
                break
            if (now := spin()) > best * TOLERANCE:
                time.sleep(1)
                continue
            best = min(best, now)
            results[cell].append(measure(*cell))
            best = min(best, results[cell][-1]["spin"])
    finally:
        provider.terminate()
        provider.wait()
    print(
        f"{STREAMS} streams, {TOKENS} palabras cada {INTERVAL} s. Control: {best:.0f} ms. Mediana."
    )
    print(
        "| Framework | Cliente | CPU por stream, ms (mín.-máx.) | Núcleo, % "
        "| Primer token p50 / p95, ms | Memoria en reposo, MiB | Por stream, KiB | Sin cancelar "
        "| Válidas |"
    )
    print("|---" * 9 + "|")
    for cell in cells:
        runs, total = valid(cell), len(results[cell])
        if not runs:
            print(f"| {cell[0]} | {cell[1]} | sin medidas válidas de {total} |")
            continue
        mid = {key: statistics.median(run[key] for run in runs) for key in runs[0]}
        costs, left = [run["cpu_ms"] for run in runs], max(run["left"] for run in results[cell])
        print(
            f"| {cell[0]} | {cell[1]} | {mid['cpu_ms']:.1f} ({min(costs):.1f}-{max(costs):.1f}) "
            f"| {mid['core']:.0f} | {mid['p50']:.1f} / {mid['p95']:.1f} | {mid['idle']:.0f} "
            f"| {mid['kib']:.0f} | {left:.0f} de 20 | {len(runs)} de {total} |"
        )


if __name__ == "__main__":
    name, *rest = sys.argv[1:] or ["5"]
    if name in CORES:
        pin(name)
        if name == "gateway":
            gateway(*rest)
        else:
            import uvloop  # type: ignore[import-not-found, unused-ignore]

            uvloop.run(upstream() if name == "upstream" else load(rest[0]))
    else:
        pin("main")
        main(int(name), float(rest[0]) if rest else 10)
