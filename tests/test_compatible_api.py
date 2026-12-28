"""T0-06: la aplicación habla Chat Completions y el proveedor, cualquier otra cosa."""

from collections.abc import Callable
from typing import Any

import pytest
from samples import (
    ANTHROPIC_HARD,
    GEMINI_HARD,
    GEMINI_STREAM,
    OPENAI_TOOLS_STREAM,
    PIXEL,
    SCHEMA,
    pieces,
    published,
    sse,
    stream,
)

from gateway.chat_completions import (
    StreamEncoder,
    Unfinished,
    Unsupported,
    build_response,
    parse_request,
    wants_usage,
)
from protocol.events import BlockDelta, BlockStart, collect
from protocol.model import Effect, Image, JsonFormat, Loss, Reasoning, Response, Stop, Text
from protocol.reading import Json, Malformed, Object, loads
from providers import chat_completions, gemini, messages
from providers.sse import Decoder, SSEParser, decode

OBFUSCATION = "stream_options.include_obfuscation"
QUESTION: Object = {"role": "user", "content": "¿Qué tiempo hace?"}
READERS = {
    "anthropic": (messages.parse_response, ANTHROPIC_HARD, ("toolu_1", "toolu_2")),
    "gemini": (gemini.parse_response, GEMINI_HARD, ("fc1", "fc2")),
}


def reply(response: Response) -> Any:
    built: Any = build_response(response, "mi-alias", 0)
    return built["choices"][0]["message"]


def continue_with(message: Json, ids: tuple[str, ...]) -> Object:
    results: list[Json] = [{"role": "tool", "tool_call_id": i, "content": "15 °C"} for i in ids]
    return {"model": "mi-alias", "messages": [QUESTION, message, *results]}


def back(name: str, body: Object) -> tuple[Any, tuple[Loss, ...]]:
    """Lo que recibe el proveedor como turno anterior del asistente."""
    _, call = parse_request(body)
    if name == "anthropic":
        sent = messages.build_request(call.value, "claude", default_max_tokens=100)
        turn: Any = sent.value["messages"]
        return turn[1]["content"], (*call.losses, *sent.losses)
    sent = gemini.build_request(call.value)
    turn = sent.value["contents"]
    return turn[1]["parts"], (*call.losses, *sent.losses)


@pytest.mark.parametrize("name", READERS)
def test_reasoning_survives_a_client_that_only_knows_openai(name: str) -> None:
    parse, body, ids = READERS[name]
    message = reply(parse(body))

    turn, losses = back(name, continue_with(message, ids))

    source: Any = body
    original = (
        source["content"] if name == "anthropic" else source["candidates"][0]["content"]["parts"]
    )
    assert turn == [{k: v for k, v in part.items() if v is not None} for part in original]
    assert losses == ()


@pytest.mark.parametrize("name", READERS)
def test_a_client_that_drops_the_field_still_works(name: str) -> None:
    parse, body, ids = READERS[name]
    message = reply(parse(body))
    del message["kronllm"]

    turn, _ = back(name, continue_with(message, ids))

    assert (
        len([part for part in turn if part.get("type") == "tool_use" or "functionCall" in part])
        == 2
    )


@pytest.mark.parametrize("name", READERS)
def test_results_sent_one_by_one_arrive_together(name: str) -> None:
    parse, body, ids = READERS[name]
    _, call = parse_request(continue_with(reply(parse(body)), ids))
    anthropic: Any = messages.build_request(call.value, "claude", default_max_tokens=100).value
    google: Any = gemini.build_request(call.value).value

    assert len(anthropic["messages"]) == len(google["contents"]) == 3
    assert len(anthropic["messages"][2]["content"]) == len(google["contents"][2]["parts"]) == 2


@pytest.mark.parametrize("edited", ["Otra cosa", "Miro París y Londres 🌦️!"])
def test_an_edited_message_loses_its_signatures(edited: str) -> None:
    message = reply(messages.parse_response(ANTHROPIC_HARD))
    message["content"] = edited

    turn, losses = back("anthropic", continue_with(message, ("toolu_1", "toolu_2")))

    assert turn[0] == {"type": "text", "text": edited}
    assert losses == (Loss("razonamiento anterior: el mensaje cambió", Effect.CONTEXT),)


@pytest.mark.parametrize(
    "field",
    ["texto", [], {"version": 2}, {"version": 1, "digest": "x"}],
)
def test_a_broken_field_is_ignored_and_declared(field: Json) -> None:
    message: Object = {"role": "assistant", "content": "Hola", "kronllm": field}

    _, call = parse_request({"model": "a", "messages": [QUESTION, message]})

    assert call.value.messages[1].content == (Text("Hola"),)
    assert len(call.losses) == 1


def test_a_plain_answer_has_nothing_extra() -> None:
    body: Any = published("openai_text.json")
    built: Any = build_response(
        chat_completions.parse_response(body), body["model"], body["created"]
    )

    message = {
        "role": "assistant",
        "content": "Hello! How can I assist you today?",
        "refusal": None,
    }
    assert built["choices"][0]["message"] == message
    assert built["choices"][0]["finish_reason"] == "stop"
    assert built["usage"]["total_tokens"] == 29


STREAMS: dict[str, tuple[bytes, Callable[[], Decoder]]] = {
    "anthropic": (stream("anthropic_tools.sse"), messages.StreamDecoder),
    "razonamiento": (stream("anthropic_thinking.sse"), messages.StreamDecoder),
    "gemini": (sse(GEMINI_STREAM), gemini.StreamDecoder),
    "openai": (sse(OPENAI_TOOLS_STREAM), chat_completions.StreamDecoder),
}


@pytest.mark.parametrize("name", STREAMS)
def test_a_translated_stream_says_the_same_as_the_original(name: str) -> None:
    data, decoder = STREAMS[name]
    original = collect(decode([data], decoder()))
    encoder = StreamEncoder("mi-alias", 0, include_usage=True)

    sent = b"".join(encoder.feed(event) for event in decode(pieces(data, 1), decoder()))

    assert sent.endswith(b"data: [DONE]\n\n")
    received = collect(decode([sent], chat_completions.StreamDecoder()))
    direct = reply(original)
    again = reply(received)
    assert (again["content"], again.get("tool_calls")) == (
        direct["content"],
        direct.get("tool_calls"),
    )
    assert received.stop is original.stop
    assert received.usage.output == original.usage.output
    # El campo llega en la última parte, igual que en la respuesta entera.
    last: Any = [loads(event, "") for event in SSEParser().feed(sent) if "finish_reason" in event][
        -1
    ]
    assert last["choices"][0]["delta"].get("kronllm") == direct.get("kronllm")


def test_silent_reasoning_keeps_the_connection_alive() -> None:
    encoder = StreamEncoder("a", 0)
    events = list(decode([stream("anthropic_thinking.sse")], messages.StreamDecoder()))
    sent = [encoder.feed(event) for event in events]

    thinking = {
        event.index
        for event in events
        if isinstance(event, BlockStart) and isinstance(event.block, Reasoning)
    }
    silent = [
        piece
        for event, piece in zip(events, sent, strict=True)
        if isinstance(event, BlockDelta) and event.index in thinking
    ]
    assert silent
    assert all(piece.startswith(b":") for piece in silent)
    assert b"I need to plan" not in b"".join(sent[:-1])


def test_a_full_request() -> None:
    parameters: Object = {"type": "object"}
    function: Object = {"name": "f", "parameters": parameters, "strict": True}
    image: Object = {"url": f"data:image/gif;base64,{PIXEL}", "detail": "low"}
    model, call = parse_request(
        {
            "model": "mi-alias",
            "messages": [
                {"role": "developer", "content": "Sé breve"},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Mira"},
                        {"type": "image_url", "image_url": image},
                    ],
                },
            ],
            "tools": [{"type": "function", "function": function}],
            "tool_choice": {"type": "function", "function": {"name": "f"}},
            "max_tokens": 10,
            "stop": "FIN",
            "reasoning_effort": "high",
            "stream": True,
        }
    )

    assert model == "mi-alias"
    assert [message.role for message in call.value.messages] == ["system", "user"]
    assert call.value.messages[1].content[1] == Image(
        media_type="image/gif", data=PIXEL, detail="low"
    )
    assert (call.value.max_output_tokens, call.value.stop) == (10, ("FIN",))
    assert call.value.tools[0].strict is True


@pytest.mark.parametrize(
    ("extra", "param"),
    [
        ({"n": 2}, "n"),
        ({"api_base": "http://169.254.169.254"}, "api_base"),
        ({"response_format": {"type": "grammar"}}, "response_format.type"),
        ({"response_format": {}}, "response_format.type"),
        ({"response_format": {"type": "json_object", "schema": {}}}, "response_format.schema"),
        (
            {"response_format": {"type": "json_schema", "json_schema": {"extra": 1}}},
            "response_format.json_schema.extra",
        ),
        ({"tools": [{"type": "web_search"}]}, "tools.type"),
        ({"messages": [{"role": "user", "content": "a", "name": "b"}]}, "messages[0].name"),
        (
            {"messages": [{"role": "user", "content": [{"type": "input_audio"}]}]},
            "messages[0].content.type",
        ),
        ({"stream": True, "stream_options": {"include_obfuscation": True}}, OBFUSCATION),
        ({"sk-abc123": 1}, "desconocido"),
        ({"messages": [{"role": "user", "content": "a", "b\nc": 1}]}, "messages[0].desconocido"),
    ],
)
def test_nothing_is_ignored_in_silence(extra: Object, param: str) -> None:
    with pytest.raises(Unsupported) as error:
        parse_request({"model": "a", "messages": [QUESTION], **extra})

    assert error.value.param == param


@pytest.mark.parametrize(
    ("extra", "where"),
    [
        ({"max_tokens": 5, "max_completion_tokens": 5000}, "max_tokens"),
        ({"max_tokens": 0}, "max_completion_tokens"),
        ({"max_completion_tokens": -1}, "max_completion_tokens"),
        ({"temperature": 2.1}, "temperature"),
        ({"temperature": -0.1}, "temperature"),
        ({"top_p": 1.1}, "top_p"),
        ({"stream": True, "stream_options": "texto"}, "stream_options"),
        ({"stream_options": {"include_usage": True}}, "stream_options"),
        ({"response_format": "json"}, "response_format"),
        ({"response_format": {"type": "json_schema"}}, "response_format.json_schema"),
        (
            {"response_format": {"type": "json_schema", "json_schema": {"name": "a"}}},
            "response_format.json_schema.schema",
        ),
        (
            {"response_format": {"type": "json_schema", "json_schema": {"schema": {}}}},
            "response_format.json_schema.name",
        ),
    ],
)
def test_an_impossible_setting_is_rejected_before_paying(extra: Object, where: str) -> None:
    with pytest.raises(Malformed) as error:
        parse_request({"model": "a", "messages": [QUESTION], **extra})

    assert error.value.where == where


@pytest.mark.parametrize(
    "extra",
    [
        {"max_tokens": 5, "max_completion_tokens": 5, "temperature": 2, "top_p": 0},
        {"max_tokens": None, "max_completion_tokens": 5, "temperature": 0, "top_p": 1},
    ],
)
def test_the_edges_of_each_setting_are_valid(extra: Object) -> None:
    _, call = parse_request({"model": "a", "messages": [QUESTION], **extra})

    assert call.value.max_output_tokens == 5
    assert (call.value.temperature, call.value.top_p) == (extra["temperature"], extra["top_p"])


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        (None, None),
        ({"type": "text"}, None),
        ({"type": "json_object"}, JsonFormat()),
        (
            {"type": "json_schema", "json_schema": {"name": "t", "schema": SCHEMA, "strict": None}},
            JsonFormat(SCHEMA, "t"),
        ),
        (
            {
                "type": "json_schema",
                "json_schema": {"name": "t", "description": "d", "schema": {}, "strict": True},
            },
            JsonFormat({}, "t", "d", strict=True),
        ),
    ],
    ids=["nada", "texto", "objeto", "esquema", "completo"],
)
def test_the_format_of_the_answer(asked: Json, expected: JsonFormat | None) -> None:
    _, call = parse_request({"model": "a", "messages": [QUESTION], "response_format": asked})

    assert call.value.response_format == expected
    assert call.losses == ()


def test_usage_is_only_promised_to_who_asks_for_it() -> None:
    assert wants_usage({"stream": True, "stream_options": {"include_usage": True}})
    assert not wants_usage({"stream": True, "stream_options": {"include_usage": False}})
    assert not wants_usage({"stream": True})


@pytest.mark.parametrize(
    "url", ["http://example.com/a.png", "file:///etc/passwd", "data:text/html;base64,AA"]
)
def test_only_https_or_inline_images(url: str) -> None:
    part: Object = {"type": "image_url", "image_url": {"url": url}}

    with pytest.raises(Malformed) as error:
        parse_request({"model": "a", "messages": [{"role": "user", "content": [part]}]})

    assert url not in str(error.value)


@pytest.mark.parametrize("stop", [Stop.PAUSED, Stop.FAILED, Stop.OTHER])
def test_an_ending_openai_cannot_express_is_an_error(stop: Stop) -> None:
    with pytest.raises(Unfinished):
        build_response(Response("1", "m", (Text("a"),), stop), "a", 0)
