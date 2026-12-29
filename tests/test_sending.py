"""Envío de una llamada, con las mismas pruebas para todos los proveedores.

**El servidor es simulado:** demuestra lo que KronLLM envía y cómo lee, no cómo se comporta cada
proveedor. Las diferencias entre ellos salen de su documentación (``providers.profiles``).
"""

import base64
import itertools
import struct
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import pytest
from samples import FORECAST, PICTURE, SCHEMA, WEATHER, ask, follow, result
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
    redirect,
    slow,
    tool_calls,
    tool_calls_stream,
)

from core.net import Outbound, Timeouts
from core.secret import Secret
from gateway import attempt
from gateway.attempt import CannotExpress
from protocol.embeddings import Embed
from protocol.events import BlockDelta, Collector, Event, Finished
from protocol.failure import Kind, UpstreamFailure
from protocol.model import (
    Call,
    Effect,
    Image,
    JsonFormat,
    Loss,
    Message,
    Reasoning,
    Response,
    Stop,
    Text,
    Tool,
    ToolCall,
    ToolChoice,
    Usage,
)
from providers.adapter import Adapter, Target
from providers.chat_completions import Dialect
from providers.compatible import Compatible
from providers.profiles import PROFILES, is_listed

CREDENTIAL = "sk-inventada-para-la-prueba"
PRIVATE = "texto privado de la cuenta"
QUICK = Timeouts(connect=2, idle=5)
# Los que hablan Chat Completions. Anthropic tiene las suyas, en test_anthropic.py.
COMPATIBLE = [kind for kind, profile in PROFILES.items() if isinstance(profile.adapter, Compatible)]
every = pytest.mark.parametrize("kind", COMPATIBLE)
both = pytest.mark.parametrize("streaming", [False, True], ids=["entera", "streaming"])
USED = Usage(input=7, output=2)


def dialect(kind: str) -> Dialect:
    adapter = PROFILES[kind].adapter
    assert isinstance(adapter, Compatible)
    return adapter.dialect


# Los que entienden un esquema para la respuesta, y los que enseñan su razonamiento.
SCHEMAS = [kind for kind in COMPATIBLE if "json_schema" not in dialect(kind).ignores]
REASONING = [kind for kind in COMPATIBLE if dialect(kind).reasoning_field]


def target(upstream: Upstream) -> Target:
    return Target(f"{upstream.url}/v1", "modelo", Secret(CREDENTIAL))


def run[T](upstream: Upstream, work: Callable[[Outbound], Awaitable[T]], **options: Any) -> T:
    async def main() -> T:
        outbound = Outbound(frozenset({f"127.0.0.1:{upstream.port}"}), **options)
        try:
            with anyio.fail_after(20):
                return await work(outbound)
        finally:
            await outbound.aclose()

    return anyio.run(main)


def send(
    upstream: Upstream,
    kind: str,
    call: Call,
    *,
    streaming: bool = False,
    timeouts: Timeouts = QUICK,
    **options: Any,
) -> Response:
    adapter, where = PROFILES[kind].adapter, target(upstream)

    async def work(outbound: Outbound) -> Response:
        if not streaming:
            return (await attempt.complete(outbound, adapter, where, call, timeouts)).value
        collector = Collector()
        async with attempt.stream(outbound, adapter, where, call, timeouts) as answer:
            async for item in answer.value:
                collector.add(item)
        return collector.response()

    return run(upstream, work, **options)


def convert(upstream: Upstream, kind: str, embed: Embed) -> Any:
    adapter, where = PROFILES[kind].adapter, target(upstream)
    return run(upstream, lambda out: attempt.embed(out, adapter, where, embed, QUICK))


def failure(upstream: Upstream, kind: str, streaming: bool = False, **options: Any) -> Any:
    with pytest.raises(UpstreamFailure) as caught:
        send(upstream, kind, ask(), streaming=streaming, **options)
    return caught.value


# --- Chat y herramientas


@every
@both
def test_chat(upstream: Upstream, kind: str, streaming: bool) -> None:
    upstream.reply(chat_stream() if streaming else chat())

    response = send(upstream, kind, ask(), streaming=streaming)

    assert response.content == (Text("Hola, mundo"),)
    assert (response.stop, response.usage, response.losses) == (Stop.END, USED, ())
    (request,) = upstream.requests
    assert (request.method, request.path) == ("POST", "/v1/chat/completions")
    assert request.headers["authorization"] == f"Bearer {CREDENTIAL}"
    assert request.headers["content-type"] == "application/json"
    body = request.json()
    assert body["model"] == "modelo"
    # Sin pedirlo, el consumo de un stream no llega y no se podría contabilizar. Mistral lo da
    # sin pedirlo.
    expected: dict[str, Any] = {"stream": True} if streaming else {}
    if streaming and dialect(kind).asks_stream_usage:
        expected["stream_options"] = {"include_usage": True}
    assert {name: value for name, value in body.items() if name.startswith("stream")} == expected


@every
@both
def test_tools_there_and_back(upstream: Upstream, kind: str, streaming: bool) -> None:
    upstream.reply(tool_calls_stream() if streaming else tool_calls())
    upstream.reply(chat_stream("Sol") if streaming else chat("Sol"))
    question = Call(ask().messages, tools=(WEATHER,))

    first = send(upstream, kind, question, streaming=streaming)
    answers = result("call_1"), result("call_2")
    second = send(upstream, kind, follow(first, *answers), streaming=streaming)

    assert first.content == tuple(ToolCall(*call) for call in CALLS)
    assert (first.stop, first.usage) == (Stop.TOOL_CALLS, USED)
    assert second.content == (Text("Sol"),)
    asked, followed = (request.json() for request in upstream.requests)
    assert asked["tools"][0]["function"]["name"] == "get_weather"
    turn, *results = followed["messages"][1:]
    assert [
        (call["id"], call["function"]["name"], call["function"]["arguments"])
        for call in turn["tool_calls"]
    ] == CALLS
    assert [item["tool_call_id"] for item in results] == ["call_1", "call_2"]


def test_the_way_of_answering_is_chosen_by_the_caller_not_the_call(upstream: Upstream) -> None:
    """Pedir un stream y leerlo como una respuesta entera sería pagar para nada."""
    upstream.reply(chat())
    call = Call(ask().messages, stream=True)
    assert send(upstream, "openai", call).content == (Text("Hola, mundo"),)
    assert "stream" not in upstream.requests[0].json()


# --- Embeddings


def packed(*numbers: float) -> bytes:
    return struct.pack(f"<{len(numbers)}f", *numbers)


@every
@pytest.mark.parametrize("in_base64", [False, True], ids=["lista", "base64"])
def test_embeddings(upstream: Upstream, kind: str, in_base64: bool) -> None:
    """Se lee cualquiera de las dos formas: hay servidores que no miran la que se pide."""
    vectors = [0.5, -1.0], [0.25, 2.0]
    upstream.reply(
        embeddings(*(base64.b64encode(packed(*v)).decode() if in_base64 else v for v in vectors))
    )

    found = convert(upstream, kind, Embed(("uno", "dos")))

    assert found.vectors == tuple(packed(*vector) for vector in vectors)
    assert found.usage == Usage(input=7, output=0)
    assert "vectors" not in repr(found)
    (request,) = upstream.requests
    assert request.path == "/v1/embeddings"
    assert request.headers["authorization"] == f"Bearer {CREDENTIAL}"
    form = {"encoding_format": "base64"} if dialect(kind).base64_vectors else {}
    assert request.json() == {"model": "modelo", "input": ["uno", "dos"], **form}


def test_vectors_go_with_their_text(upstream: Upstream) -> None:
    body = (
        b'{"model": "m", "data": [{"index": 1, "embedding": [2]}, {"index": 0, "embedding": [1]}]}'
    )
    upstream.reply(Reply(body=body))
    found = convert(upstream, "openai", Embed(("uno", "dos")))
    assert found.vectors == (packed(1), packed(2))
    assert found.usage.input is None  # desconocido, no cero


@pytest.mark.parametrize(
    "reply",
    [
        embeddings([1.0, 2.0]),
        embeddings([1.0, 2.0], [1.0, 2.0], [1.0, 2.0]),
        embeddings([1.0, 2.0], [1.0]),
        embeddings([1.0, 2.0], [1.0, None]),
        embeddings([1.0, 2.0], [1.0, "2"]),
        embeddings([1.0, 2.0], [1.0, 1e300]),
        embeddings([1.0, 2.0], "AAAA*AAA"),
        embeddings([1.0, 2.0], "AAAAAAA="),
        embeddings([1.0, 2.0], base64.b64encode(packed(1, float("nan"))).decode()),
        embeddings([], []),
        embeddings([1.0], [1.0]),
        Reply(body=b'{"model": "m", "data": null}'),
    ],
    ids=[
        *("falta uno", "sobra uno", "otro tamaño", "nulo", "texto", "no cabe", "no es base64"),
        *("a medias", "nan", "vacíos", "no son las pedidas", "sin datos"),
    ],
)
def test_wrong_vectors_are_never_handed_over(upstream: Upstream, reply: Reply) -> None:
    upstream.reply(reply)
    with pytest.raises(UpstreamFailure) as caught:
        convert(upstream, "openai", Embed(("uno", "dos"), dimensions=2))
    assert caught.value.kind is Kind.UNCERTAIN


def test_a_repeated_position_does_not_hide_a_missing_vector(upstream: Upstream) -> None:
    entry = b'{"index": 0, "embedding": [1]}'
    last = b'{"index": 1, "embedding": [1]}'
    upstream.reply(
        Reply(body=b'{"model": "m", "data": [' + b", ".join([entry, entry, last]) + b"]}")
    )
    with pytest.raises(UpstreamFailure):
        convert(upstream, "openai", Embed(("uno", "dos")))


# --- Lo que un proveedor no puede cumplir se dice antes de enviar


STRICT = Tool("get_weather", None, {"type": "object"}, strict=True)
CONTRACT = {
    "tool_choice": Call(ask().messages, (WEATHER,), ToolChoice("required")),
    "parallel_tool_calls": Call(ask().messages, (WEATHER,), parallel_tool_calls=False),
    "strict": Call(ask().messages, (STRICT,)),
    "imagen por dirección": Call(
        (Message("user", (Image(url="https://example.com/a.png", detail="low"),)),)
    ),
}


@every
@pytest.mark.parametrize("what", CONTRACT)
def test_what_ollama_ignores_is_not_sent(upstream: Upstream, kind: str, what: str) -> None:
    upstream.reply(chat())
    if kind != "ollama":
        send(upstream, kind, CONTRACT[what])
        assert len(upstream.requests) == 1
        return
    for streaming in (False, True):
        with pytest.raises(CannotExpress, match=what) as caught:
            send(upstream, kind, CONTRACT[what], streaming=streaming)
        assert Loss(what, Effect.CONTRACT) in caught.value.losses
    assert upstream.requests == []


def test_forbidding_tools_in_ollama_means_not_sending_them(upstream: Upstream) -> None:
    upstream.reply(chat())
    call = Call(ask().messages, (WEATHER,), ToolChoice("none"))
    adapter, where = PROFILES["ollama"].adapter, target(upstream)

    answer = run(upstream, lambda out: attempt.complete(out, adapter, where, call, QUICK))

    assert not {"tools", "tool_choice"} & upstream.requests[0].json().keys()
    assert answer.losses == (Loss("tools", Effect.CONTEXT),)


def test_ollama_gets_an_embedded_image_without_its_detail(upstream: Upstream) -> None:
    upstream.reply(chat())
    picture = Image(media_type=PICTURE.media_type, data=PICTURE.data, detail="low")
    adapter, where = PROFILES["ollama"].adapter, target(upstream)
    call = Call((Message("user", (picture,)),))

    answer = run(upstream, lambda out: attempt.complete(out, adapter, where, call, QUICK))

    (part,) = upstream.requests[0].json()["messages"][0]["content"]
    assert part["image_url"].keys() == {"url"}
    assert answer.losses == (Loss("detail", Effect.STYLE),)


@every
@both
def test_any_json(upstream: Upstream, kind: str, streaming: bool) -> None:
    upstream.reply(chat_stream('{"a"', ":1}") if streaming else chat('{"a":1}'))
    call = Call(ask().messages, (WEATHER,), response_format=JsonFormat())

    assert send(upstream, kind, call, streaming=streaming).content == (Text('{"a":1}'),)
    assert upstream.requests[0].json()["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("kind", SCHEMAS)
def test_a_schema_for_the_answer(upstream: Upstream, kind: str) -> None:
    upstream.reply(chat("{}"))
    adapter, where = PROFILES[kind].adapter, target(upstream)
    call = Call(ask().messages, response_format=FORECAST)

    answer = run(upstream, lambda out: attempt.complete(out, adapter, where, call, QUICK))

    sent = upstream.requests[0].json()["response_format"]
    asked = {"name": "tiempo", "schema": SCHEMA, "strict": True}
    if kind == "ollama":
        assert answer.losses == (Loss("response_format.description", Effect.CONTEXT),)
    else:
        assert answer.losses == ()
        asked["description"] = "El tiempo en un lugar"
    assert sent == {"type": "json_schema", "json_schema": asked}
    # Hay modelos que escriben los campos en el orden del esquema.
    assert list(sent["json_schema"]["schema"]["properties"]) == ["zona", "grados"]


@pytest.mark.parametrize("kind", SCHEMAS)
@pytest.mark.parametrize("what", ["streaming", "herramientas"])
def test_groq_does_not_combine_a_schema(upstream: Upstream, kind: str, what: str) -> None:
    streaming = what == "streaming"
    upstream.reply(chat_stream() if streaming else chat())
    tools = () if streaming else (WEATHER,)
    call = Call(ask().messages, tools, response_format=JsonFormat(SCHEMA, "tiempo"))
    if kind != "groq":
        send(upstream, kind, call, streaming=streaming)
        assert len(upstream.requests) == 1
        return
    with pytest.raises(CannotExpress, match=f"json_schema con {what}"):
        send(upstream, kind, call, streaming=streaming)
    assert upstream.requests == []


@every
def test_the_size_of_a_vector(upstream: Upstream, kind: str) -> None:
    upstream.reply(embeddings([1.0, 2.0]))
    embed = Embed(("uno",), dimensions=2)
    if kind == "groq":
        with pytest.raises(CannotExpress, match="dimensions"):
            convert(upstream, kind, embed)
        assert upstream.requests == []
    else:
        convert(upstream, kind, embed)
        assert upstream.requests[0].json()[dialect(kind).dimensions_field] == 2


@every
def test_the_seed_uses_the_name_each_one_documents(upstream: Upstream, kind: str) -> None:
    upstream.reply(chat())
    send(upstream, kind, Call(ask().messages, seed=7))
    body = upstream.requests[0].json()
    assert {key: value for key, value in body.items() if "seed" in key} == {
        dialect(kind).seed_field: 7
    }


@pytest.mark.parametrize("kind", sorted(set(COMPATIBLE) - set(SCHEMAS)))
def test_without_schemas_any_json_is_not_enough(upstream: Upstream, kind: str) -> None:
    upstream.reply(chat("{}"))
    call = Call(ask().messages, response_format=FORECAST)
    with pytest.raises(CannotExpress, match="json_schema"):
        send(upstream, kind, call)
    assert upstream.requests == []


# Dónde está cada uno y si pide credencial. Sin dirección, cada instalación pone la suya.
WHERE = {
    "azure-openai": (None, True),
    "mistral": ("https://api.mistral.ai/v1", True),
    "deepseek": ("https://api.deepseek.com", True),
    "huggingface": ("https://router.huggingface.co/v1", True),
    "vllm": (None, False),
    "lmstudio": (None, False),
}


@pytest.mark.parametrize(("kind", "where"), WHERE.items())
def test_where_each_one_is(kind: str, where: tuple[str | None, bool]) -> None:
    profile = PROFILES[kind]
    assert (profile.base_url, profile.needs_credential) == where


def test_a_model_can_name_who_runs_it() -> None:
    models = {"deepseek-ai/DeepSeek-V4-Pro"}
    assert is_listed("huggingface", "deepseek-ai/DeepSeek-V4-Pro:fastest", models)
    assert is_listed("huggingface", "deepseek-ai/DeepSeek-V4-Pro", models)
    assert not is_listed("huggingface", "otro:fastest", models)
    assert not is_listed("openai", "deepseek-ai/DeepSeek-V4-Pro:x", models)


@every
def test_the_output_limit_uses_the_name_each_one_documents(upstream: Upstream, kind: str) -> None:
    upstream.reply(chat())
    send(upstream, kind, Call(ask().messages, max_output_tokens=50))
    name = dialect(kind).max_tokens_field
    body = upstream.requests[0].json()
    assert {key: value for key, value in body.items() if key.startswith("max")} == {name: 50}


@pytest.mark.parametrize("kind", REASONING)
@both
def test_reasoning_comes_back_and_returns(upstream: Upstream, kind: str, streaming: bool) -> None:
    base = {"id": "1", "model": "m"}
    field = dialect(kind).reasoning_field
    assert field is not None
    text = {field: "Pienso", "content": "Sol"}
    if streaming:
        choice = {"index": 0, "delta": text, "finish_reason": "stop"}
        upstream.reply(Reply(headers=SSE, chunks=[event({**base, "choices": [choice]})]))
    else:
        choice = {"index": 0, "message": text, "finish_reason": "stop"}
        upstream.reply(Reply(body=event({**base, "choices": [choice]})[6:]))
    upstream.reply(chat())

    response = send(upstream, kind, ask(), streaming=streaming)
    send(upstream, kind, ask(Message("assistant", response.content)))

    assert response.content == (Reasoning("Pienso", {dialect(kind).origin: {}}), Text("Sol"))
    assert upstream.requests[1].json()["messages"][1] == {"role": "assistant", **text}


# --- Fallos: siempre los mismos, y sin el texto del proveedor


async def once(outbound: Outbound, adapter: Adapter, where: Target, streaming: bool) -> None:
    if streaming:
        async with attempt.stream(outbound, adapter, where, ask(), QUICK):
            pass
    else:
        await attempt.complete(outbound, adapter, where, ask(), QUICK)


FAILURES = {
    (400, "invalid_request_error"): Kind.REJECTED,
    (401, "invalid_api_key"): Kind.CREDENTIAL,
    (402, "x"): Kind.QUOTA,
    (403, "x"): Kind.CREDENTIAL,
    (404, "model_not_found"): Kind.NOT_FOUND,
    (408, "x"): Kind.UNCERTAIN,
    (413, "x"): Kind.REJECTED,
    (422, "x"): Kind.REJECTED,
    (429, "rate_limit_exceeded"): Kind.RATE_LIMITED,
    (429, "slow_down"): Kind.RATE_LIMITED,
    (429, "insufficient_quota"): Kind.QUOTA,
    (429, "credit_balance_exhausted"): Kind.QUOTA,
    (429, "project_spend_limit_exceeded"): Kind.QUOTA,
    (429, "organization_usage_limit_exceeded"): Kind.QUOTA,
    (498, "x"): Kind.OVERLOADED,
    (500, "x"): Kind.SERVER,
    (502, "x"): Kind.SERVER,
    (503, "server_is_overloaded"): Kind.OVERLOADED,
    (504, "x"): Kind.UNCERTAIN,
    (529, "x"): Kind.OVERLOADED,
    (202, "x"): Kind.UNCERTAIN,
}


@pytest.mark.parametrize(("answer", "expected"), FAILURES.items(), ids=str)
def test_an_error_is_classified(
    upstream: Upstream, answer: tuple[int, str], expected: Kind
) -> None:
    upstream.always(error(*answer))

    async def work(outbound: Outbound) -> None:
        for profile in map(PROFILES.get, COMPATIBLE):
            assert profile is not None
            for streaming in (False, True):
                with pytest.raises(UpstreamFailure) as caught:
                    await once(outbound, profile.adapter, target(upstream), streaming)
                found = caught.value
                assert (found.kind, found.status, found.code) == (expected, *answer)

    run(upstream, work)
    # Una petición por llamada: aquí no se repite nada.
    assert len(upstream.requests) == 2 * len(COMPATIBLE)


TOLD = "Invalid parameter: 'response_format' is not supported with this model"


@every
@both
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ({"message": PRIVATE, "param": "response_format"}, Kind.FORMAT),
        ({"message": PRIVATE, "param": "response_format.json_schema.schema"}, Kind.FORMAT),
        ({"message": f"{TOLD} {PRIVATE}", "param": None}, Kind.FORMAT),
        (f"{TOLD} {PRIVATE}", Kind.FORMAT),
        # OpenAI exige la palabra «JSON» en los mensajes: el modelo sí lo admite.
        ({"message": f"{TOLD} {PRIVATE}", "param": "messages"}, Kind.REJECTED),
        ({"message": PRIVATE, "param": 7}, Kind.REJECTED),
        (None, Kind.REJECTED),
    ],
    ids=["param", "dentro", "mensaje", "solo texto", "otro campo", "ilegible", "nada"],
)
def test_a_model_without_that_format_is_told_apart(
    upstream: Upstream, kind: str, streaming: bool, error: object, expected: Kind
) -> None:
    upstream.reply(Reply(400, body=event({"error": error})[6:]))

    found = failure(upstream, kind, streaming)

    assert found.kind is expected
    assert PRIVATE not in "".join(traceback.format_exception(found)) + repr(vars(found))


def test_only_a_rejection_can_blame_the_format(upstream: Upstream) -> None:
    upstream.reply(Reply(500, body=event({"error": {"param": "response_format"}})[6:]))
    assert failure(upstream, "openai").kind is Kind.SERVER


def test_the_type_also_tells_a_spent_account(upstream: Upstream) -> None:
    upstream.reply(
        Reply(429, body=b'{"error": {"code": "otro_codigo", "type": "insufficient_quota"}}')
    )
    assert failure(upstream, "openai").kind is Kind.QUOTA


@pytest.mark.parametrize(
    ("asked", "expected"),
    [("3", 3), ("0.5", 0.5), ("-1", None), ("nan", None), ("mañana", None), ("1e9", None)],
)
def test_the_wait_the_provider_asks_for(
    upstream: Upstream, asked: str, expected: float | None
) -> None:
    upstream.reply(error(429, Retry_After=asked.encode().decode("latin-1")))
    assert failure(upstream, "openai").retry_after == expected


@every
@both
@pytest.mark.parametrize("status", [200, 401, 500])
def test_nothing_private_in_a_failure(
    upstream: Upstream, kind: str, streaming: bool, status: int
) -> None:
    detail = {"message": PRIVATE, "code": PRIVATE, "type": PRIVATE}
    for named in (detail, PRIVATE):
        body = event({"error": named})
        if status == 200 and streaming:
            upstream.reply(Reply(headers=SSE, chunks=[body]))
        else:
            upstream.reply(Reply(status, body=body[6:]))
        found = failure(upstream, kind, streaming)
        shown = "".join(traceback.format_exception(found)) + repr(vars(found))
        assert PRIVATE not in shown
        assert CREDENTIAL not in shown


@both
@pytest.mark.parametrize(
    "reply",
    [
        Reply(body=b"<html>"),
        Reply(body=b"[]"),
        Reply(body=b"{}"),
        Reply(body=chat().body, cut=True),
        cut_stream("Hola"),
        redirect("http://example.com/"),
    ],
    ids=["html", "lista", "vacía", "cortada", "stream cortado", "redirección"],
)
def test_an_accepted_call_without_a_valid_answer_may_have_been_charged(
    upstream: Upstream, streaming: bool, reply: Reply
) -> None:
    upstream.reply(reply)
    assert failure(upstream, "openai", streaming).kind is Kind.UNCERTAIN


@both
def test_silence_and_size_have_a_limit(upstream: Upstream, streaming: bool) -> None:
    upstream.reply(slow(chat(), delay=3))
    brief = Timeouts(connect=2, idle=0.2)
    assert failure(upstream, "openai", streaming, timeouts=brief).kind is Kind.UNCERTAIN
    upstream.reply(endless_stream())
    limited = failure(upstream, "openai", streaming, max_response=200_000)
    assert limited.kind is Kind.UNCERTAIN


def test_a_huge_error_is_not_read_whole(upstream: Upstream) -> None:
    sent = itertools.count(1)
    upstream.reply(Reply(503, chunks=(b"x" * 65536 for _ in sent)))
    assert failure(upstream, "openai").kind is Kind.OVERLOADED
    assert upstream.disconnected.wait(5)
    assert next(sent) < 400  # 25 MiB: lo que puede quedar en los búferes, y no los 64 permitidos


@both
def test_failures_before_sending_are_told_apart(upstream: Upstream, streaming: bool) -> None:
    async def work(outbound: Outbound, url: str) -> None:
        await once(outbound, PROFILES["openai"].adapter, Target(url, "m"), streaming)

    with pytest.raises(UpstreamFailure) as blocked:
        run(upstream, lambda out: work(out, "http://127.0.0.2:1/v1"))
    assert blocked.value.kind is Kind.BLOCKED

    async def closed() -> None:
        # El puerto 1 no lo usa nadie.
        await work(Outbound(frozenset({"127.0.0.1:1"})), "http://127.0.0.1:1/v1")

    with pytest.raises(UpstreamFailure) as missing:
        anyio.run(closed)
    assert missing.value.kind is Kind.NOT_CONNECTED
    assert upstream.requests == []


def test_without_credential_none_is_sent(upstream: Upstream) -> None:
    upstream.reply(chat())
    where, adapter = Target(f"{upstream.url}/v1", "m"), PROFILES["ollama"].adapter
    run(upstream, lambda out: attempt.complete(out, adapter, where, ask(), QUICK))
    assert "authorization" not in upstream.requests[0].headers


# --- Streaming


def read(
    upstream: Upstream, use: Callable[[Event], Awaitable[bool]], timeouts: Timeouts = QUICK
) -> None:
    """Lee hasta que ``use`` diga que basta."""

    async def work(outbound: Outbound) -> None:
        adapter, where = PROFILES["openai"].adapter, target(upstream)
        async with attempt.stream(outbound, adapter, where, ask(), timeouts) as answer:
            async for item in answer.value:
                if await use(item):
                    break

    run(upstream, work)


def test_what_arrived_before_a_cut_is_handed_over(upstream: Upstream) -> None:
    upstream.reply(cut_stream("Hola"))
    seen: list[Event] = []

    async def keep(item: Event) -> bool:
        seen.append(item)
        return False

    with pytest.raises(UpstreamFailure) as caught:
        read(upstream, keep)
    assert caught.value.kind is Kind.UNCERTAIN
    assert BlockDelta(0, "Hola") in seen
    assert not any(isinstance(item, Finished) for item in seen)


def test_a_cut_without_the_usage_is_not_a_finished_answer(upstream: Upstream) -> None:
    choice = {"index": 0, "delta": {"content": "Sol"}, "finish_reason": "stop"}
    last = event({"id": "1", "model": "m", "choices": [choice]})
    upstream.reply(Reply(headers=SSE, chunks=[last], cut=True))
    assert failure(upstream, "openai", streaming=True).kind is Kind.UNCERTAIN


def test_each_part_is_handed_over_as_it_arrives(upstream: Upstream) -> None:
    """El stream no termina nunca: si se juntara antes de entregar, no llegaría nada."""
    upstream.reply(endless_stream(10))

    async def first(item: Event) -> bool:
        return isinstance(item, BlockDelta)

    read(upstream, first)
    assert upstream.disconnected.wait(5)


def test_cancelling_disconnects_the_provider(upstream: Upstream) -> None:
    upstream.reply(endless_stream(10))

    async def work(outbound: Outbound) -> None:
        adapter, where = PROFILES["openai"].adapter, target(upstream)
        with anyio.move_on_after(0.3) as scope:
            async with attempt.stream(outbound, adapter, where, ask(), QUICK) as answer:
                async for _ in answer.value:
                    pass
        assert scope.cancelled_caught
        # Antes de cerrar ``outbound``, que también cortaría.
        assert await anyio.to_thread.run_sync(upstream.disconnected.wait, 5)

    run(upstream, work)


def test_a_failure_of_the_reader_is_not_blamed_on_the_provider(upstream: Upstream) -> None:
    upstream.reply(chat_stream())

    async def broken(item: Event) -> bool:
        raise RuntimeError

    with pytest.raises(RuntimeError):
        read(upstream, broken)


def test_done_ends_the_answer_although_the_connection_stays_open(upstream: Upstream) -> None:
    whole = b"".join(chat_stream().chunks or ())
    seen: list[Event] = []

    async def keep(item: Event) -> bool:
        seen.append(item)
        return False

    for ending in (
        Reply(headers=SSE, chunks=[whole], cut=True),
        Reply(headers=SSE, chunks=[whole, event({"error": "tarde"})]),
    ):
        seen.clear()
        upstream.reply(ending)
        read(upstream, keep)
        assert [type(item) for item in seen].count(Finished) == 1
        assert isinstance(seen[-1], Finished)


def test_groq_reports_usage_and_errors_in_its_own_field(upstream: Upstream) -> None:
    choice = {"index": 0, "delta": {"content": "Sol"}, "finish_reason": "stop"}
    base = {"id": "1", "model": "m", "choices": [choice]}
    usage = {"prompt_tokens": 7, "completion_tokens": 2}
    upstream.reply(
        Reply(headers=SSE, chunks=[event({**base, "x_groq": {"id": "r", "usage": usage}})]),
        Reply(headers=SSE, chunks=[event({**base, "x_groq": {"error": PRIVATE}})]),
    )
    assert send(upstream, "groq", ask(), streaming=True).usage == USED
    assert failure(upstream, "groq", streaming=True).kind is Kind.UNCERTAIN
