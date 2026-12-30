"""El servidor de verdad en un puerto local, con una instancia preparada y un cliente HTTP.

Quien lo use importa las dos *fixtures*, ``an_instance`` y ``a_server``.
"""

import http.client
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from upstream import Upstream

from access.keys import create_key
from catalog.services import save_alias, save_provider
from config.server import listen
from core import master_key
from core.secret import Secret
from core.settings import load
from gateway.app import Limits, create_app
from gateway.tracing import Tracing
from installation.health import failing
from routing.shared import Coordinator
from tenancy.models import Organization
from tenancy.services import default_organization

CREDENTIAL = "sk-credencial-inventada"
PROMPT = "pregunta-privada"
DONE = "[DONE]"


@contextmanager
def listening(app: Any) -> Iterator[int]:
    """El mismo servidor que ``kronllm serve``, en un puerto libre."""
    config = listen(app, "127.0.0.1", 0)
    config.timeout_graceful_shutdown = 2
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        while not server.started:
            assert thread.is_alive()
            time.sleep(0.01)
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(15)


class Answer:
    def __init__(self, reply: http.client.HTTPResponse) -> None:
        self.status = reply.status
        self.headers = {name.lower(): value for name, value in reply.getheaders()}
        self.body = reply.read()

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def error(self) -> Any:
        return self.json()["error"]

    def events(self) -> list[Any]:
        """Lo que llegó por el stream, con ``[DONE]`` como texto."""
        found = [part[6:] for part in self.body.decode().split("\n\n") if part[:6] == "data: "]
        return [part if part == DONE else json.loads(part) for part in found]


class Client:
    def __init__(self, port: int, key: str) -> None:
        self.port, self.key = port, key

    def open(
        self, method: str, path: str, body: Any = None, **headers: str
    ) -> http.client.HTTPConnection:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        sent = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        sent |= {name.replace("_", "-"): value for name, value in headers.items()}
        if body is not None and not isinstance(body, bytes | Iterator):
            body = json.dumps(body).encode()
        connection.request(method, path, body, sent)
        return connection

    def send(self, method: str, path: str, body: Any = None, **headers: str) -> Answer:
        connection = self.open(method, path, body, **headers)
        try:
            return Answer(connection.getresponse())
        finally:
            connection.close()

    def ask(self, model: str = "asistente", **options: Any) -> Answer:
        return self.send("POST", "/v1/chat/completions", question(model, **options))


def question(model: str = "asistente", **options: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": PROMPT}], **options}


@pytest.fixture(name="mine")
def an_instance(tmp_path: Path, settings: Any, upstream: Upstream) -> Organization:
    """Una instancia con un proveedor, dos alias y su clave maestra."""
    environment = {
        "KRONLLM_DATA_DIR": str(tmp_path),
        "KRONLLM_PRIVATE_PROVIDERS": f"127.0.0.1:{upstream.port}",
    }
    settings.KRONLLM = load(environment)
    master_key.create(settings.KRONLLM)
    organization = default_organization()
    for name, kind in (("nube", "openai"), ("casa", "ollama")):
        save_provider(
            organization, name, kind, base_url=f"{upstream.url}/v1", credential=Secret(CREDENTIAL)
        )
    save_alias(organization, "asistente", provider="nube", model="modelo-real")
    save_alias(organization, "local", provider="casa", model="llama")
    return organization


type Serve = Callable[..., Client]


@pytest.fixture(name="serve")
def a_server(mine: Organization, settings: Any) -> Iterator[Serve]:
    running = []

    def start(
        limits: Limits | None = None,
        metrics_token: Secret[str] | None = None,
        traces: Tracing | None = None,
        shared: Coordinator | None = None,
        key: str | None = None,
        **options: Any,
    ) -> Client:
        if key is None:
            key = create_key(mine, "app", **options)[1].reveal()
        private = settings.KRONLLM.private_providers
        chosen = limits or Limits()
        app = create_app(
            failing, private, chosen, metrics_token=metrics_token, traces=traces, shared=shared
        )
        context = listening(app)
        running.append(context)
        return Client(context.__enter__(), key)

    yield start
    for context in running:
        context.__exit__(None, None, None)
