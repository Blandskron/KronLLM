"""T1-08 y T1-12: el servidor (SECURITY.md, A-02, A-03, A-05, A-06, A-08, A-09 y A-17).

El servidor es el de verdad, en un puerto local. **El proveedor es simulado.**
"""

import base64
import json
import logging
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from django.db import OperationalError
from samples import WEATHER
from serving import CREDENTIAL, DONE, PROMPT, Answer, Client, Serve, a_server, an_instance, question  # noqa: F401
from simultaneous import simultaneous
from upstream import (
    CALLS,
    SSE,
    Reply,
    Upstream,
    chat,
    chat_stream,
    cut_stream,
    embeddings,
    endless_stream,
    error,
    event,
    slow,
    tool_calls_stream,
)

import tenancy.live
from access.keys import load_keys, revoke_key
from catalog import live
from catalog.live import Reader
from catalog.models import Credential
from catalog.services import save_alias, save_provider
from config import cli
from core.logs import JsonFormatter
from core.net import probe
from core.secret import Secret
from core.settings import load
from gateway import chat_completions, snapshot
from gateway.app import Limits, create_app
from gateway.errors import UPSTREAM
from installation import health
from installation.health import failing
from installation.services import rotate_master_key
from protocol.failure import Kind
from tenancy.models import Organization

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
ANSWER = "respuesta-privada"


# --- Entrar


ROUTES = [
    ("GET", "/v1/models"),
    ("GET", "/v1/models/asistente"),
    ("POST", "/v1/chat/completions"),
    ("POST", "/v1/embeddings"),
]
# Sin clave. Añadir una exige decidir aquí que puede verla cualquiera.
OPEN = [("GET", "/health/live"), ("GET", "/health/ready")]
# Con su propio token, y solo si se configura (T5-03).
METRICS = ("GET", "/metrics")


def test_every_route_needs_a_key(serve: Serve, upstream: Upstream) -> None:
    client = serve()
    app = create_app(failing)
    declared = {(m, r.path) for r in app.routes for m in getattr(r, "methods", ())}  # type: ignore[attr-defined]
    known = {(m, path.replace("asistente", "{alias}")) for m, path in ROUTES}
    assert declared == known | set(OPEN) | {METRICS}

    other = client.key[:-1] + ("a" if client.key[-1] != "a" else "b")
    for method, path in ROUTES:
        for given in ("", "Bearer ", f"Bearer {other}", client.key, f"Basic {client.key}"):
            answer = client.send(method, path, question(), Authorization=given)
            assert (answer.status, answer.error["code"]) == (401, "invalid_api_key")
            assert answer.headers["www-authenticate"] == "Bearer"
    assert upstream.requests == []


def test_nothing_else_is_exposed(serve: Serve) -> None:
    client = serve()
    for path in ("/", "/docs", "/redoc", "/openapi.json", "/v1", "/v1/models/", "/login/"):
        answer = client.send("GET", path)
        assert (answer.status, answer.error["code"]) == (404, "not_found")
    answer = client.send("GET", "/v1/chat/completions")
    assert (answer.status, answer.error["code"]) == (405, "method_not_allowed")


def test_what_is_listed_is_what_can_be_used(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    client = serve(aliases=["local"])
    upstream.always(chat())
    listed = client.send("GET", "/v1/models").json()

    assert listed["object"] == "list"
    (model,) = listed["data"]
    assert (model["id"], model["object"], model["owned_by"]) == ("local", "model", "kronllm")
    assert client.send("GET", "/v1/models/local").json() == model
    assert client.ask("local").status == 200
    # Uno que existe y no puede usar responde igual que uno que no existe.
    refused = [client.ask(name) for name in ("asistente", "otro")]
    refused += [client.send("GET", f"/v1/models/{name}") for name in ("asistente", "otro")]
    assert {answer.status for answer in refused} == {404}
    assert len({answer.body for answer in refused}) == 1
    assert len(upstream.requests) == 1


def test_a_local_key_never_reaches_an_external_provider(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    """T2-01: ni para usarlo ni para listarlo, aunque la clave valga para todos los alias."""
    save_provider(mine, "casa", "ollama", base_url=f"{upstream.url}/v1", boundary="local")
    client = serve(local_only=True)
    upstream.always(chat())

    assert [model["id"] for model in client.send("GET", "/v1/models").json()["data"]] == ["local"]
    assert client.ask("local").status == 200
    refused = [client.ask("asistente"), client.send("GET", "/v1/models/asistente")]
    assert {answer.status for answer in refused} == {404}
    assert len(upstream.requests) == 1
    # Si quien administra cambia la frontera, deja de llegar en 5 segundos como mucho.
    save_provider(mine, "casa", "ollama", base_url=f"{upstream.url}/v1")
    deadline = time.monotonic() + 10
    while client.ask("local").status != 404:
        assert time.monotonic() < deadline
        time.sleep(0.2)


def test_an_alias_with_several_destinations(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    """T3-01: el preferido si puede cumplirlo, con el permiso y la frontera de cada destino."""
    save_provider(mine, "casa", "ollama", base_url=f"{upstream.url}/v1", boundary="local")
    several = [
        {"provider": "casa", "model": "llama", "tools": False},
        {"provider": "nube", "model": "modelo-real", "priority": 2},
    ]
    save_alias(mine, "mixto", destinations=several, allow_external=True)
    upstream.always(chat())
    tools = [{"type": "function", "function": {"name": "f"}}]
    client, local = serve(), serve(local_only=True)

    assert client.ask("mixto").status == 200
    assert client.ask("mixto", tools=tools).status == 200
    assert [request.json()["model"] for request in upstream.requests] == ["llama", "modelo-real"]
    # Una clave local no llega al destino externo: sin él, nadie admite herramientas.
    refused = local.ask("mixto", tools=tools)
    assert (refused.status, refused.error["code"]) == (400, "unsupported_capability")
    assert local.ask("mixto").status == 200
    assert len(upstream.requests) == 3
    # Cada clave ve lo que admiten los destinos a los que llega, sin saber cuáles son.
    shown = local.send("GET", "/v1/models/mixto").json()["capabilities"]
    assert shown == {"tools": {"value": False, "source": "declared"}}
    assert client.send("GET", "/v1/models/mixto").json()["capabilities"] == {}


def test_another_organization_is_out_of_reach(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    save_provider(other, "ajeno", "ollama", base_url=f"{upstream.url}/v1")
    save_alias(other, "ajeno", provider="ajeno", model="m")
    client = serve()

    names = [model["id"] for model in client.send("GET", "/v1/models").json()["data"]]
    assert names == ["asistente", "local"]
    assert client.ask("ajeno").status == 404
    assert upstream.requests == []


# --- Chat


def test_chat(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(chat("Hola"))
    client = serve()

    answer = client.ask(max_tokens=9, temperature=0.5)

    assert answer.status == 200
    body = answer.json()
    assert (body["model"], body["object"]) == ("asistente", "chat.completion")
    assert body["choices"][0]["message"]["content"] == "Hola"
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
    (request,) = upstream.requests
    sent = request.json()
    assert (sent["model"], sent["max_completion_tokens"]) == ("modelo-real", 9)
    assert request.headers["authorization"] == f"Bearer {CREDENTIAL}"
    assert client.key not in str(request)


def test_a_stream_arrives_as_it_is_written(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(slow(chat_stream("uno", "dos"), pause=0.4))
    client = serve()
    connection = client.open(
        "POST",
        "/v1/chat/completions",
        question(stream=True, stream_options={"include_usage": True}),
    )
    reply = connection.getresponse()
    assert reply.headers["content-type"] == "text/event-stream"
    arrivals = []
    while line := reply.readline():
        if b'"content":"' in line and b'"content":""' not in line:
            arrivals.append(time.monotonic())
    connection.close()
    assert len(arrivals) == 2
    assert arrivals[1] - arrivals[0] > 0.2


@pytest.mark.parametrize("usage", [False, True])
def test_a_whole_stream(serve: Serve, upstream: Upstream, usage: bool) -> None:
    upstream.reply(chat_stream("uno", "dos"))
    options: dict[str, Any] = {"stream_options": {"include_usage": True}} if usage else {}
    *chunks, done = serve().ask(stream=True, **options).events()

    assert done == DONE
    assert {chunk["model"] for chunk in chunks} == {"asistente"}
    assert [c["usage"]["total_tokens"] for c in chunks if c.get("usage")] == [9] * usage
    choices = [chunk["choices"][0] for chunk in chunks if chunk["choices"]]
    assert "".join(c["delta"].get("content") or "" for c in choices) == "unodos"
    assert choices[-1]["finish_reason"] == "stop"


def test_tools_are_carried_not_run(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(tool_calls_stream())
    function = {"name": WEATHER.name, "parameters": WEATHER.parameters}
    tools = [{"type": "function", "function": function}]

    events = serve().ask(stream=True, tools=tools).events()

    calls: dict[int, list[str]] = {}
    for chunk in events[:-1]:
        for part in chunk["choices"][0]["delta"].get("tool_calls", []):
            call = calls.setdefault(part["index"], [part.get("id", ""), "", ""])
            call[1] += part["function"].get("name", "")
            call[2] += part["function"].get("arguments", "")
    assert [tuple(call) for call in calls.values()] == CALLS
    assert len(upstream.requests) == 1


def test_connections_to_the_provider_are_used_again(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(chat_stream(), chat(), chat_stream(), chat())
    client = serve()
    for streaming in (True, False, True, False):
        assert client.ask(stream=streaming).status == 200
    assert len({request.port for request in upstream.requests}) == 1


def test_what_was_left_out_is_said(serve: Serve, upstream: Upstream) -> None:
    upstream.always(chat())
    client = serve()
    part = {
        "type": "image_url",
        "image_url": {"url": "data:image/gif;base64,AA==", "detail": "low"},
    }
    messages = [{"role": "user", "content": [part]}]

    answer = client.ask("local", messages=messages)

    assert answer.status == 200
    assert answer.headers["x-kronllm-dropped-params"] == "detail"
    assert "x-kronllm-dropped-params" not in client.ask().headers


@pytest.mark.parametrize("stream", [False, True])
def test_a_model_without_json_is_a_400_that_says_so(
    serve: Serve, upstream: Upstream, stream: bool
) -> None:
    refused = {"message": ANSWER, "type": "invalid_request_error", "param": "response_format"}
    upstream.reply(Reply(400, body=json.dumps({"error": refused}).encode()))

    answer = serve().ask(response_format={"type": "json_object"}, stream=stream)

    assert answer.status == 400
    assert answer.error["code"] == "unsupported_capability"
    assert answer.error["param"] == "response_format"
    assert "response_format" in answer.error["message"]
    assert ANSWER not in answer.error["message"]
    assert answer.headers["x-should-retry"] == "false"
    assert len(upstream.requests) == 1


def test_what_kronlearn_sends(serve: Serve, upstream: Upstream) -> None:
    """Su ``OpenAICompatibleProvider`` en modo JSON, leído en su código el 2026-12-28."""
    upstream.reply(chat('{"nota": 7}'))

    answer = serve().ask(temperature=0.2, max_tokens=800, response_format={"type": "json_object"})

    assert answer.json()["choices"][0]["message"]["content"] == '{"nota": 7}'
    assert upstream.requests[0].json()["response_format"] == {"type": "json_object"}


# --- Embeddings


def test_embeddings(serve: Serve, upstream: Upstream) -> None:
    upstream.always(embeddings([0.5, -1.0], [0.25, 2.0]))
    client = serve()
    ask = {"model": "asistente", "input": ["uno", "dos"]}

    numbers = client.send("POST", "/v1/embeddings", ask).json()
    packed = client.send("POST", "/v1/embeddings", {**ask, "encoding_format": "base64"}).json()

    assert numbers["model"] == "asistente"
    assert numbers["usage"] == {"prompt_tokens": 7, "total_tokens": 7}
    assert [item["embedding"] for item in numbers["data"]] == [[0.5, -1.0], [0.25, 2.0]]
    assert [item["index"] for item in packed["data"]] == [0, 1]
    assert [struct.unpack("<2f", base64.b64decode(i["embedding"])) for i in packed["data"]] == [
        (0.5, -1.0),
        (0.25, 2.0),
    ]
    assert upstream.requests[0].json()["model"] == "modelo-real"


@pytest.mark.parametrize(
    ("change", "code", "param"),
    [
        ({"input": []}, "invalid_request", "input"),
        ({"input": ""}, "invalid_request", "input"),
        ({"input": ["a", ""]}, "invalid_request", "input"),
        ({"input": ["a"] * 2049}, "invalid_request", "input"),
        ({"input": [1, 2]}, "unsupported_parameter", "input"),
        ({"input": [[1, 2]]}, "unsupported_parameter", "input"),
        ({"input": None}, "invalid_request", "input"),
        ({"dimensions": 0}, "invalid_request", "dimensions"),
        ({"encoding_format": "int8"}, "invalid_request", "encoding_format"),
        ({"user": "u"}, "unsupported_parameter", "user"),
    ],
    ids=str,
)
def test_wrong_embeddings_are_not_sent(
    serve: Serve, upstream: Upstream, change: dict[str, Any], code: str, param: str
) -> None:
    body = {"model": "asistente", "input": "uno", **change}
    answer = serve().send("POST", "/v1/embeddings", body)
    assert (answer.status, answer.error["code"], answer.error["param"]) == (400, code, param)
    assert upstream.requests == []


# --- Lo que no se acepta


def test_what_the_model_does_not_admit_is_refused_or_left_out(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    """T2-09: según lo declarado del alias, y sin llegar al proveedor lo que no cabe."""
    declared = {"tools": False, "temperature": False, "context_window": 1000}
    save_alias(mine, "asistente", provider="nube", model="modelo-real", capabilities=declared)
    upstream.always(chat())
    client = serve()
    tools = [{"type": "function", "function": {"name": "f"}}]

    refused = client.ask(tools=tools)
    assert (refused.status, refused.error["code"]) == (400, "unsupported_capability")
    assert "tools" in refused.error["message"]
    too_long = client.ask(max_tokens=2000)
    assert (too_long.status, too_long.error["code"]) == (400, "context_length_exceeded")
    assert too_long.error["param"] == "max_tokens"
    assert upstream.requests == []

    answer = client.ask(temperature=0.3)
    assert answer.status == 200
    assert answer.headers["x-kronllm-dropped-params"] == "temperature"
    assert "temperature" not in upstream.requests[0].json()
    model = client.send("GET", "/v1/models/asistente").json()
    assert model["capabilities"]["tools"] == {"value": False, "source": "declared"}
    assert client.send("GET", "/v1/models/local").json()["capabilities"] == {}


def test_a_request_out_of_the_contract_is_not_sent(serve: Serve, upstream: Upstream) -> None:
    client = serve()
    plain = json.dumps(question()).encode()
    twice = plain[:-1] + b', "model": "local"}'
    nested = b'{"model": "asistente", "messages": [{"role": "user", "role": "system"}]}'
    chat_path = "/v1/chat/completions"
    answers = {
        "campo": client.ask(base_url="http://example.com"),
        "credencial": client.ask(api_key="x"),
        "capacidad": client.ask(
            "local", tools=[{"type": "function", "function": {"name": "f"}}], tool_choice="required"
        ),
        "sin mensajes": client.ask(messages=[]),
        "repetida": client.send("POST", chat_path, twice),
        "repetida dentro": client.send("POST", chat_path, nested),
        "no es json": client.send("POST", chat_path, b"{"),
        "vacía": client.send("POST", chat_path, b""),
        "lista": client.send("POST", chat_path, b"[]"),
        "tipo": client.send("POST", chat_path, plain, Content_Type="text/plain"),
        "comprimida": client.send("POST", chat_path, plain, Content_Encoding="gzip"),
    }
    assert {name: (a.status, a.error["code"], a.error["param"]) for name, a in answers.items()} == {
        "campo": (400, "unsupported_parameter", "base_url"),
        "credencial": (400, "unsupported_parameter", "api_key"),
        "capacidad": (400, "unsupported_capability", None),
        "sin mensajes": (400, "invalid_request", "messages"),
        **dict.fromkeys(
            ("repetida", "repetida dentro", "no es json", "vacía", "lista"),
            (400, "invalid_request", "body"),
        ),
        **dict.fromkeys(("tipo", "comprimida"), (415, "unsupported_media_type", None)),
    }
    assert {answer.error["type"] for answer in answers.values()} == {"invalid_request_error"}
    assert upstream.requests == []


def test_the_size_of_a_request_is_limited(serve: Serve, upstream: Upstream) -> None:
    upstream.always(chat())
    client = serve(Limits(body=2000))
    path = "/v1/chat/completions"
    assert client.ask(messages=[{"role": "user", "content": "a" * 1500}]).status == 200

    announced = client.ask(messages=[{"role": "user", "content": "a" * 2000}])
    # Sin decir cuánto mide: hay que contar lo que llega.
    unannounced = client.send("POST", path, iter([b"a" * 1500, b"a" * 1500]))

    # Lo anunciado basta para rechazarla: no se espera a que llegue.
    connection = client.open("POST", path, b"{", Content_Length="2001")
    started = time.monotonic()
    waiting = Answer(connection.getresponse())
    connection.close()
    assert time.monotonic() - started < 5

    for answer in (announced, unannounced, waiting):
        assert (answer.status, answer.error["code"]) == (413, "request_too_large")
    assert len(upstream.requests) == 1


def test_a_body_that_never_ends_is_not_waited_for(serve: Serve) -> None:
    client = serve(Limits(upload=0.3))
    connection = client.open("POST", "/v1/chat/completions", b"{", Content_Length="500")
    answer = Answer(connection.getresponse())
    connection.close()
    assert (answer.status, answer.error["code"]) == (408, "request_timeout")


# --- Fallos del proveedor


FAILURES = {
    Kind.RATE_LIMITED: error(429, Retry_After="3"),
    Kind.OVERLOADED: error(503),
    Kind.QUOTA: error(429, "insufficient_quota"),
    Kind.CREDENTIAL: error(401),
    Kind.NOT_FOUND: error(404),
    Kind.REJECTED: error(400, "context_length_exceeded"),
    Kind.SERVER: error(500),
    Kind.UNCERTAIN: error(504),
}


# T3-02: con un solo destino, solo se repite en el mismo lo que con seguridad no se cobró, y si la
# espera cabe en el plazo. El 429 pide 3 segundos y el plazo es de 2,5: no se repite.
REPEATED = {Kind.OVERLOADED: 3}


@pytest.mark.parametrize("kind", FAILURES)
def test_a_failure_of_the_provider(serve: Serve, upstream: Upstream, kind: Kind) -> None:
    upstream.always(FAILURES[kind])
    client = serve(replace(Limits(), total=2.5))
    answers = [client.ask(), client.ask(stream=True)]
    answers.append(client.send("POST", "/v1/embeddings", {"model": "asistente", "input": "a"}))

    expected = UPSTREAM[kind]
    for answer in answers:
        assert (answer.status, answer.error["code"]) == (expected.status, expected.code)
        # Lo que ya repitió KronLLM no lo repite además el SDK.
        again = expected.again and kind not in REPEATED
        assert (answer.headers.get("x-should-retry") != "false") is again
        assert answer.headers.get("retry-after") == ("3" if kind is Kind.RATE_LIMITED else None)
        assert "Fallo" not in answer.body.decode()  # el texto del proveedor
    if kind is Kind.REJECTED:
        assert "(context_length_exceeded)" in answers[0].error["message"]
    assert len(upstream.requests) == 3 * REPEATED.get(kind, 1)


def test_only_what_surely_was_not_charged_can_be_repeated() -> None:
    assert UPSTREAM.keys() == set(Kind)
    again = {kind for kind, known in UPSTREAM.items() if known.again}
    assert again == {Kind.NOT_CONNECTED, Kind.RATE_LIMITED, Kind.OVERLOADED}


def test_a_provider_that_is_not_there(serve: Serve, mine: Organization, settings: Any) -> None:
    settings.KRONLLM = load(
        {
            "KRONLLM_DATA_DIR": str(settings.KRONLLM.data_dir),
            "KRONLLM_PRIVATE_PROVIDERS": "127.0.0.1:1",
        }
    )
    save_provider(mine, "apagado", "ollama", base_url="http://127.0.0.1:1/v1")
    save_alias(mine, "apagado", provider="apagado", model="m")
    client = serve(Limits(connect=1))
    for name, code in (("apagado", "provider_unreachable"), ("local", "provider_blocked")):
        assert client.ask(name).error["code"] == code


def test_a_failure_before_the_first_part_keeps_its_status(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(Reply(headers=SSE, chunks=[event({"error": {"code": "server_error"}})]))
    answer = serve().ask(stream=True)
    assert (answer.status, answer.error["code"]) == (502, "provider_interrupted")


def test_a_cut_is_said_inside_the_stream_and_not_repeated(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(cut_stream("Media"), chat_stream())
    answer = serve().ask(stream=True)

    assert answer.status == 200
    *_, content, last = answer.events()
    assert content["choices"][0]["delta"]["content"] == "Media"
    assert last["error"]["code"] == "provider_interrupted"
    assert len(upstream.requests) == 1


@pytest.mark.parametrize("streaming", [False, True])
def test_an_answer_that_cannot_be_told_is_a_failure(
    serve: Serve, upstream: Upstream, streaming: bool
) -> None:
    """Un final desconocido no se cuenta como si hubiera terminado bien."""
    part = {"content": "a"}
    choice = {"index": 0, "finish_reason": "otro", "delta": part, "message": part}
    data = event({"id": "1", "model": "m", "choices": [choice]})
    upstream.reply(Reply(headers=SSE, chunks=[data]) if streaming else Reply(body=data[6:]))
    answer = serve().ask(stream=streaming)
    failure = answer.events()[-1]["error"] if streaming else answer.error
    assert failure["code"] == "provider_interrupted"


# --- Tiempos


def test_the_first_part_has_its_own_limit(serve: Serve, upstream: Upstream) -> None:
    client = serve(Limits(first=0.4, idle=5, connect=0.2))
    upstream.reply(slow(chat_stream(), delay=3), slow(chat_stream(), pause=3))
    for _ in range(2):  # sin cabeceras, y con ellas pero sin nada más
        started = time.monotonic()
        answer = client.ask(stream=True)
        assert (answer.status, answer.error["code"]) == (502, "provider_interrupted")
        assert time.monotonic() - started < 1.5
    # Sin streaming, la respuesta llega entera y al final: ese límite no se aplica.
    upstream.reply(slow(chat(), delay=1))
    assert client.ask().status == 200


def test_silence_between_parts_has_a_limit(serve: Serve, upstream: Upstream) -> None:
    client = serve(Limits(idle=0.3))
    first, *_ = chat_stream("Media").chunks or ()

    def silent() -> Iterator[bytes]:
        yield first
        time.sleep(3)

    upstream.reply(Reply(headers=SSE, chunks=silent()))
    started = time.monotonic()
    assert client.ask(stream=True).events()[-1]["error"]["code"] == "provider_interrupted"
    assert time.monotonic() - started < 2


def test_a_sign_of_life_counts_and_is_passed_on(serve: Serve, upstream: Upstream) -> None:
    waiting = [b": trabajando\n\n"] * 4
    upstream.reply(
        slow(Reply(headers=SSE, chunks=[*waiting, *(chat_stream().chunks or ())]), pause=0.3)
    )
    answer = serve(Limits(idle=0.6, first=0.6)).ask(stream=True)
    assert answer.events()[-1] == DONE
    assert answer.body.count(b": sigue") >= 4


@pytest.mark.parametrize("streaming", [False, True])
def test_the_whole_answer_has_a_limit(serve: Serve, upstream: Upstream, streaming: bool) -> None:
    upstream.reply(slow(endless_stream(10), pause=0.05))
    started = time.monotonic()
    answer = serve(Limits(total=0.6)).ask(stream=streaming)
    failure = answer.events()[-1]["error"] if streaming else answer.error
    assert failure["code"] == "provider_interrupted"
    assert time.monotonic() - started < 5
    assert upstream.disconnected.wait(5)


# --- Irse


@pytest.mark.parametrize("kind", ["entera", "stream", "embeddings"])
def test_leaving_disconnects_the_provider(serve: Serve, upstream: Upstream, kind: str) -> None:
    upstream.reply(slow(endless_stream(10), pause=0.02))
    client = serve()
    if kind == "embeddings":
        body = {"model": "asistente", "input": "a"}
        connection = client.open("POST", "/v1/embeddings", body)
    else:
        body = question(stream=kind == "stream")
        connection = client.open("POST", "/v1/chat/completions", body)
    if kind == "stream":
        connection.getresponse().readline()
    else:
        while not upstream.requests:
            time.sleep(0.01)
    assert not upstream.disconnected.is_set()

    connection.close()

    assert upstream.disconnected.wait(5)


def test_who_does_not_read_does_not_fill_the_memory(serve: Serve, upstream: Upstream) -> None:
    sent = 0

    def many() -> Iterator[bytes]:
        nonlocal sent
        part = next(iter(chat_stream("x" * 60_000).chunks or ()))
        while True:
            sent += 1
            yield part

    upstream.reply(Reply(headers=SSE, chunks=many()))
    connection = serve().open("POST", "/v1/chat/completions", question(stream=True))
    try:
        # Llena los búferes, tarde lo que tarde el equipo, y ahí se detiene.
        deadline, before = time.monotonic() + 15, -1
        while sent == 0 or sent != before:
            assert time.monotonic() < deadline, "sigue recibiendo sin que nadie lea"
            before = sent
            time.sleep(1)
        # Unos 30 MB: más de lo que cabe en los búferes de cualquier sistema, y menos de los
        # 64 MiB en que se corta una respuesta, que también la detendrían.
        assert sent < 500
    finally:
        connection.close()
    assert upstream.disconnected.wait(5)


# --- Cambios con el servidor en marcha


def test_revoking_a_key_shuts_it_out_within_five_seconds(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(chat())
    client = serve()
    assert client.ask().status == 200

    revoke_key(mine, client.key)
    started = time.monotonic()
    while client.ask().status == 200:
        assert time.monotonic() - started < 5
        time.sleep(0.05)
    assert client.ask().status == 401


def test_rotating_the_master_key_does_not_stop_the_server(
    serve: Serve, mine: Organization, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenancy.live, "REFRESH", 0)
    upstream.always(chat())
    client = serve()
    assert client.ask().status == 200

    assert rotate_master_key()

    assert client.ask().status == 200
    save_provider(mine, "nube", "openai", base_url=f"{upstream.url}/v1", credential=Secret("nueva"))
    assert client.ask().status == 200
    sent = [request.headers["authorization"] for request in upstream.requests]
    assert sent == [f"Bearer {CREDENTIAL}"] * 2 + ["Bearer nueva"]


def test_a_rotation_that_ends_halfway_through_a_reading(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La base se lee antes de la rotación y la clave maestra, después."""
    real: Any = vars(live)["cipher"]
    turns: list[object] = []

    def late() -> Any:
        if not turns:
            turns.append(simultaneous(1, lambda _: rotate_master_key()))
        return real()

    monkeypatch.setattr(live, "cipher", late)
    routes = Reader().read()
    assert turns == [[True]]
    found = routes.find(mine.pk, "asistente")
    assert found is not None
    (route,) = found.routes
    assert route.target is not None
    assert route.target.credential is not None
    assert route.target.credential.reveal() == CREDENTIAL


def test_a_running_server_does_not_need_the_master_key_file(
    serve: Serve, upstream: Upstream, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenancy.live, "REFRESH", 0)
    upstream.always(chat())
    client = serve()
    assert client.ask().status == 200
    settings.KRONLLM.master_key_file.unlink()
    assert client.ask().status == 200


def test_a_credential_that_does_not_open_only_stops_its_aliases(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(chat())
    rows = Credential.objects.in_organization(mine)
    other = rows.get(provider__name="casa")
    rows.filter(provider__name="nube").update(sealed=other.sealed)
    client = serve()
    answer = client.ask()
    assert (answer.status, answer.error["code"]) == (503, "credential_unreadable")
    assert answer.headers["x-should-retry"] == "false"
    assert client.ask("local").status == 200


def test_without_database_it_keeps_answering(
    serve: Serve, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenancy.live, "REFRESH", 0)
    upstream.always(chat())
    real, down = load_keys, threading.Event()

    def reading() -> Any:
        if down.is_set():
            time.sleep(1)  # lo que tarda en darse por vencida
            raise OperationalError
        return real()

    monkeypatch.setattr(snapshot, "load_keys", reading)
    client = serve()
    down.set()
    early = client.ask()
    assert (early.status, early.error["code"]) == (503, "unavailable")
    down.clear()
    assert client.ask().status == 200
    down.set()
    assert client.ask().status == 200
    # Sabiendo que falla, no se hace esperar a nadie más.
    started = time.monotonic()
    assert client.ask().status == 200
    assert time.monotonic() - started < 0.8
    down.clear()


# --- Sondas


def test_live_looks_at_nothing(serve: Serve, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "is_migrated", lambda: pytest.fail("mira la base"))
    answer = serve().send("GET", "/health/live", Authorization="")
    assert (answer.status, answer.json()) == (200, {"ok": True})
    assert answer.headers["cache-control"] == "no-store"


def test_ready_says_what_fails_and_the_rest_keeps_working(
    serve: Serve, upstream: Upstream, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenancy.live, "REFRESH", 0)
    upstream.always(chat())
    client = serve()

    def ready() -> tuple[int, Any]:
        answer = client.send("GET", "/health/ready", Authorization="")
        return answer.status, answer.json()

    assert ready() == (200, {"ok": True, "failing": []})
    # Que falle un proveedor no es cosa de esta instancia: reiniciarla no lo arregla.
    upstream.always(error(500))
    assert client.ask().status == 502
    assert ready()[0] == 200
    upstream.always(chat())

    def down() -> bool:
        raise OperationalError("servidor y usuario")

    monkeypatch.setattr(health, "is_migrated", down)
    assert ready() == (503, {"ok": False, "failing": ["database"]})
    monkeypatch.setattr(health, "is_migrated", lambda: False)
    settings.KRONLLM.master_key_file.unlink()
    assert ready() == (503, {"ok": False, "failing": ["migrations", "master_key"]})
    assert client.ask().status == 200


def test_many_probes_are_one_reading(serve: Serve, monkeypatch: pytest.MonkeyPatch) -> None:
    """No lleva clave: preguntar sin parar no debe cargar la base."""
    looked = []

    def look() -> bool:
        looked.append(1)
        return True

    monkeypatch.setattr(health, "is_migrated", look)
    client = serve()
    for _ in range(10):
        assert client.send("GET", "/health/ready").status == 200
    assert len(looked) <= 2


def test_the_container_probe_asks_only_this_machine(
    serve: Serve, capsys: pytest.CaptureFixture[str]
) -> None:
    port = serve().port
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        nobody = unused.getsockname()[1]

    assert (probe(port), probe(nobody), probe(port, "/v1/models")) == (200, None, 401)
    assert cli.main(["health", "--port", str(port)]) == 0
    assert cli.main(["health", "--port", str(nobody)]) == 1
    assert f"no responde en el puerto {nobody}" in capsys.readouterr().err


# --- Registro

type Journal = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def journal(caplog: pytest.LogCaptureFixture) -> Iterator[Journal]:
    """Lo que ``kronllm serve`` escribiría, con cualquier biblioteca hablando de más."""
    # Ese destino es el mismo para todas las pruebas: hay que dejarlo como estaba.
    before = caplog.handler.formatter
    caplog.handler.setFormatter(JsonFormatter())
    caplog.set_level(logging.DEBUG)

    def lines() -> list[dict[str, Any]]:
        return [json.loads(line) for line in caplog.text.splitlines()]

    yield lines
    caplog.handler.setFormatter(before)


def requests(journal: Journal, expected: int) -> list[dict[str, Any]]:
    """La línea se escribe al acabar, justo después de que el cliente tenga su respuesta."""
    deadline = time.monotonic() + 5
    while True:
        found = [line for line in journal() if line["logger"] == "kronllm.request"]
        if len(found) >= expected or time.monotonic() > deadline:
            assert len(found) == expected
            return found
        time.sleep(0.01)


def test_every_answer_has_its_own_identifier(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(chat(), chat_stream(), error(500))
    client = serve()
    theirs = {"X_Request_Id": "elegido-por-otro"}
    answers = [client.send("POST", "/v1/chat/completions", question(), **theirs)]
    answers += [client.ask(stream=True), client.ask(), client.ask("otro")]
    paths = ("/health/live", "/health/ready", "/v1/models", "/nada", "/v1/embeddings")
    answers += [client.send("GET", path, **theirs) for path in paths]
    answers.append(client.send("GET", "/v1/models", Authorization=""))

    identifiers = [answer.headers["x-request-id"] for answer in answers]
    assert all(re.fullmatch(r"[0-9a-f]{32}", identifier) for identifier in identifiers)
    assert len(set(identifiers)) == len(answers)


def test_a_correlation_is_returned_only_if_it_looks_like_one(
    serve: Serve, journal: Journal
) -> None:
    client = serve()
    good = ["3f2b8c1e-7a4d-4e0b-9c55-0a1b2c3d4e5f", "4bf92f3577b34da6a3ce929d0e0e4736"]
    bad = [client.key, "pregunta-privada", "a" * 37, "a" * 15, "", "\u00e9" * 16]
    returned = [
        client.send("GET", "/v1/models", X_Correlation_Id=given).headers.get("x-correlation-id")
        for given in (*good, *bad)
    ]
    assert returned == [*good, *[None] * len(bad)]
    written = [line.get("correlation_id") for line in requests(journal, len(returned))]
    assert written == returned


def test_a_request_leaves_one_line(serve: Serve, upstream: Upstream, journal: Journal) -> None:
    # Pide esperar más de lo que puede durar la petición: no se repite (T3-02).
    upstream.reply(chat(), chat_stream(), cut_stream("Media"), error(429, Retry_After="999"))
    client = serve()
    answers = [client.ask(), client.ask(stream=True), client.ask(stream=True), client.ask("local")]
    answers += [client.ask("otro"), client.send("GET", "/v1/models/local")]
    answers += [client.send("GET", "/v1/models", Authorization=""), client.send("GET", "/x")]
    answers.append(client.send("GET", "/v1/embeddings"))
    # Las sondas que van bien no se anotan.
    assert client.send("GET", "/health/ready").status == 200

    lines = requests(journal, len(answers))
    chat_path, key = "/v1/chat/completions", client.key.rpartition("_")[0]
    names = ("method", "route", "status", "code", "key", "alias", "stream")
    assert [tuple(line.get(name) for name in names) for line in lines] == [
        ("POST", chat_path, 200, None, key, "asistente", False),
        ("POST", chat_path, 200, None, key, "asistente", True),
        ("POST", chat_path, 200, "provider_interrupted", key, "asistente", True),
        ("POST", chat_path, 429, "provider_rate_limited", key, "local", False),
        ("POST", chat_path, 404, "model_not_found", key, None, False),
        ("GET", "/v1/models/{alias}", 200, None, key, "local", None),
        ("GET", "/v1/models", 401, "invalid_api_key", None, None, None),
        ("GET", None, 404, "not_found", None, None, None),
        ("GET", "/v1/embeddings", 405, "method_not_allowed", None, None, None),
    ]
    assert [line["request_id"] for line in lines] == [a.headers["x-request-id"] for a in answers]
    assert all(line["duration_ms"] > 0 for line in lines)


@pytest.mark.parametrize("streaming", [False, True])
def test_who_leaves_is_written_down(
    serve: Serve, upstream: Upstream, journal: Journal, streaming: bool
) -> None:
    upstream.reply(slow(endless_stream(10), pause=0.02))
    connection = serve().open("POST", "/v1/chat/completions", question(stream=streaming))
    if streaming:
        connection.getresponse().readline()
    else:
        while not upstream.requests:
            time.sleep(0.01)
    connection.close()
    (line,) = requests(journal, 1)
    # Si ya había empezado a responder, ese es el código que se envió.
    assert (line["status"], line["code"]) == (200 if streaming else 499, "client_closed")


# --- Lo que no sale


@pytest.mark.parametrize("broken", [False, True])
def test_no_secret_nor_content_is_written_down(
    serve: Serve,
    upstream: Upstream,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    journal: Journal,
    broken: bool,
) -> None:

    def fail(*_: object) -> None:
        raise RuntimeError(PROMPT)

    if broken:
        monkeypatch.setattr(chat_completions, "build_response", fail)
        monkeypatch.setattr(chat_completions.StreamEncoder, "feed", fail)
    detail = {"error": {"message": ANSWER, "code": ANSWER}}
    upstream.reply(chat(ANSWER), chat_stream(ANSWER), cut_stream(ANSWER))
    upstream.reply(Reply(400, body=json.dumps(detail).encode()))
    client = serve()
    answers = [client.ask(), *(client.ask(stream=True) for _ in range(2)), client.ask()]
    client.send("POST", f"/v1/chat/completions?key={client.key}", b'{"' + PROMPT.encode())
    client.send("POST", "/v1/chat/completions", question() | {PROMPT: 1})
    # En cada sitio que quien llama puede escribir y el registro podría copiar.
    client.send("GET", f"/v1/models/{client.key}")
    client.send("GET", f"/{client.key}/{PROMPT}")
    client.send(client.key.replace("_", "-"), "/v1/models")
    client.ask(client.key)
    client.ask(PROMPT)
    for name in ("X_Request_Id", "X_Correlation_Id", "User_Agent", "Referer", "Cookie", PROMPT):
        client.send("GET", "/v1/models", **{name: client.key})
    with socket.create_connection(("127.0.0.1", client.port)) as raw:
        raw.sendall(f"{PROMPT} {client.key}\r\n\r\n".encode())
        assert b" 400 " in raw.recv(1000)
    requests(journal, len(answers) + 13)

    written = caplog.text + "".join(capfd.readouterr())
    for secret in (client.key, client.key.split("_")[2], CREDENTIAL, PROMPT, ANSWER):
        assert secret not in written
    if broken:
        assert "fallo interno: RuntimeError" in caplog.text
        codes = [answer.error["code"] for answer in answers]
        assert codes == ["internal_error"] * 3 + ["provider_rejected"]
        assert answers[0].headers["x-should-retry"] == "false"
        internal = [line for line in journal() if line["level"] == "ERROR"]
        assert [line["request_id"] for line in internal] == [
            answer.headers["x-request-id"] for answer in answers[:3]
        ]
    assert not any(CREDENTIAL in str(answer.body) for answer in answers)


# --- La orden


def kronllm(*arguments: str) -> list[str]:
    code = "import sys; from config.cli import main; sys.exit(main(sys.argv[1:]))"
    return [sys.executable, "-c", code, *arguments]


def test_from_an_empty_folder_to_an_answer(tmp_path: Path, upstream: Upstream) -> None:
    """Cada orden en su proceso, como lo hará quien lo instale. **El proveedor es simulado.**"""
    data = tmp_path / "datos"
    data.mkdir()
    (tmp_path / "clave-del-proveedor").write_text(CREDENTIAL, encoding="utf-8")
    file = tmp_path / "kronllm.toml"
    file.write_text(
        f"""
        [providers.nube]
        kind = "openai-compatible"
        base_url = "{upstream.url}/v1"
        credential_file = "clave-del-proveedor"

        [aliases.asistente]
        provider = "nube"
        model = "modelo-real"
        """,
        encoding="utf-8",
    )
    environment = {k: v for k, v in os.environ.items() if k[:8] != "KRONLLM_"}
    environment |= {"KRONLLM_DATA_DIR": str(data), "PYTHONUTF8": "1"}
    environment["KRONLLM_PRIVATE_PROVIDERS"] = f"127.0.0.1:{upstream.port}"
    environment["DJANGO_SETTINGS_MODULE"] = "config.settings"
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    options: dict[str, Any] = {"env": environment, "cwd": Path(__file__).parent.parent}
    written = []

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            kronllm(*arguments), capture_output=True, encoding="utf-8", timeout=60, **options
        )
        written.append(done.stdout + done.stderr)
        return done

    early = run("serve", "--port", str(port))
    assert early.returncode == 1
    assert "kronllm migrate" in early.stderr
    assert run("migrate").returncode == 0
    applied = run("apply", "--file", str(file))
    assert (applied.returncode, applied.stdout.splitlines()) == (
        0,
        ["proveedor nube: creado", "alias asistente: creado"],
    ), applied.stderr
    key = run("keys", "create", "app").stdout.strip()
    models = json.dumps({"object": "list", "data": [{"id": "modelo-real"}]}).encode()
    upstream.reply(Reply(body=models), chat("Hola"))
    examined = run("doctor", "--json")
    assert (examined.returncode, json.loads(examined.stdout)["ok"]) == (0, True)

    server = subprocess.Popen(
        kronllm("serve", "--port", str(port)),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        **options,
    )
    try:
        assert server.stderr is not None
        assert f"http://127.0.0.1:{port}/v1" in server.stderr.readline()
        client, deadline = Client(port, key), time.monotonic() + 20
        while True:
            try:
                answer = client.send("GET", "/v1/models")
                break
            except ConnectionRefusedError:
                assert time.monotonic() < deadline
                time.sleep(0.05)
        assert [model["id"] for model in answer.json()["data"]] == ["asistente"]
        assert "server" not in answer.headers
        assert client.ask().json()["choices"][0]["message"]["content"] == "Hola"
        assert upstream.requests[-1].headers["authorization"] == f"Bearer {CREDENTIAL}"
        assert upstream.requests[-1].json()["model"] == "modelo-real"
        # Con el servidor en marcha: el consumo se guarda en un segundo, y sin pararlo.
        while not (spent := json.loads(run("usage", "--json").stdout)["totals"]):
            assert time.monotonic() < deadline + 20
        assert [(total["name"], total["input_tokens"]) for total in spent] == [("asistente", 7)]
    finally:
        server.terminate()
        output, rest = server.communicate(timeout=20)
    assert rest == ""
    lines = [json.loads(line) for line in output.splitlines()]
    assert [(line["message"], line["status"], line["key"]) for line in lines] == [
        ("petición", 200, key.rpartition("_")[0])
    ] * 2
    assert lines[1]["alias"] == "asistente"
    events = [json.loads(line) for line in run("audit").stdout.splitlines()]
    assert [(event["actor"], event["action"]) for event in events] == [
        ("terminal", action)
        for action in (
            *("master_key.create", "provider.create", "credential.set", "alias.create"),
            "api_key.create",
        )
    ]
    # La clave solo la escribe la orden que la crea.
    [created] = [text for text in written if key in text]
    assert created.startswith(key)
    for secret in (CREDENTIAL, PROMPT):
        assert secret not in "".join([*written, output])
    assert key not in output


def test_a_busy_port_is_said(tmp_path: Path) -> None:
    environment = {k: v for k, v in os.environ.items() if k[:8] != "KRONLLM_"}
    environment |= {"KRONLLM_DATA_DIR": str(tmp_path), "PYTHONUTF8": "1"}
    environment["DJANGO_SETTINGS_MODULE"] = "config.settings"
    options: dict[str, Any] = {"env": environment, "cwd": Path(__file__).parent.parent}
    subprocess.run(kronllm("migrate"), check=True, capture_output=True, **options)
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = str(busy.getsockname()[1])
        done = subprocess.run(
            kronllm("serve", "--port", port),
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            **options,
        )
    assert done.returncode != 0
    (line,) = [json.loads(line) for line in done.stdout.splitlines()]
    assert (line["level"], port in line["message"]) == ("ERROR", True)


@pytest.mark.parametrize("port", ["0", "65536", "x", "-1"])
def test_an_impossible_port_is_rejected(port: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as end:
        cli.main(["serve", f"--port={port}"])
    assert end.value.code == 2
    assert "65535" in capsys.readouterr().err
