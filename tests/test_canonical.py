"""T0-06: el modelo canónico no pierde nada sin decirlo.

La prueba que importa es la **ida y vuelta**: lo que responde un proveedor, convertido a canónico
y enviado de vuelta en la petición siguiente, es lo mismo que llegó.
"""

from collections.abc import Callable
from typing import Any

import pytest
from samples import (
    ANTHROPIC_HARD,
    FORECAST,
    GEMINI_HARD,
    GEMINI_STREAM,
    OPENAI_TOOLS_STREAM,
    PICTURE,
    SCHEMA,
    WEATHER,
    ask,
    follow,
    pieces,
    published,
    result,
    same_json,
    sse,
    stream,
)

from protocol.events import Heartbeat, Interrupted, UpstreamError, collect
from protocol.model import (
    Call,
    Effect,
    Image,
    JsonFormat,
    Loss,
    Message,
    Opaque,
    Reasoning,
    Response,
    Stop,
    Text,
    ToolCall,
    ToolChoice,
    ToolResult,
    Usage,
)
from protocol.reading import Json, Malformed, Object, as_object, loads, wire
from providers import chat_completions, gemini, messages
from providers.chat_completions import Dialect
from providers.sse import Decoder, SSEParser, decode

DEEPSEEK = Dialect(origin="deepseek", reasoning_field="reasoning_content")


def to_anthropic(call: Call, **options: Any) -> Any:
    return messages.build_request(call, "claude", default_max_tokens=1000, **options)


def read(data: bytes, decoder: Decoder, seed: int = 0) -> Response:
    return collect(decode(pieces(data, seed), decoder))


# --- Ida y vuelta con el mismo proveedor


def test_anthropic_gets_its_turn_back_untouched() -> None:
    response = messages.parse_response(ANTHROPIC_HARD)
    request = to_anthropic(follow(response, result("toolu_1"), result("toolu_2", is_error=True)))

    sent: Any = request.value["messages"]
    original: Any = ANTHROPIC_HARD["content"]
    # «citations: null» no dice nada y es lo único que no vuelve.
    text = {"type": "text", "text": original[2]["text"]}
    assert sent[1] == {"role": "assistant", "content": [*original[:2], text, *original[3:]]}
    assert [part["tool_use_id"] for part in sent[2]["content"]] == ["toolu_1", "toolu_2"]
    assert sent[2]["content"][1]["is_error"] is True
    assert request.losses == response.losses == ()


def test_gemini_gets_each_signature_back_in_its_part() -> None:
    response = gemini.parse_response(GEMINI_HARD)
    request = gemini.build_request(follow(response, result("fc1"), result("fc2", is_error=True)))

    contents: Any = request.value["contents"]
    original: Any = GEMINI_HARD["candidates"]
    assert contents[1] == original[0]["content"]
    # Los dos resultados juntos: intercalados con las llamadas son un 400.
    assert [part["functionResponse"]["id"] for part in contents[2]["parts"]] == ["fc1", "fc2"]
    assert contents[2]["parts"][1]["functionResponse"]["response"] == {"error": "15 °C"}
    assert response.stop is Stop.TOOL_CALLS
    assert request.losses == response.losses == ()


def test_openai_gets_its_turn_back_untouched() -> None:
    body: Any = published("openai_tools.json")
    response = chat_completions.parse_response(body)
    request = chat_completions.build_request(follow(response, result("call_abc123")), "gpt")

    original = body["choices"][0]["message"]
    sent: Any = request.value["messages"]
    assert sent[1] == original
    assert sent[2] == {"role": "tool", "tool_call_id": "call_abc123", "content": "15 °C"}
    assert request.losses == response.losses == ()


def test_a_compatible_gets_its_reasoning_back() -> None:
    message: Object = {"role": "assistant", "content": "Sol", "reasoning_content": "Pienso"}
    choice: Object = {"index": 0, "message": message, "finish_reason": "stop"}
    body: Object = {"id": "1", "model": "deepseek-flash", "choices": [choice]}
    response = chat_completions.parse_response(body, DEEPSEEK)
    call = ask(Message("assistant", response.content))

    back: Any = chat_completions.build_request(call, "deepseek-flash", DEEPSEEK).value["messages"]
    assert back[1] == message
    elsewhere = chat_completions.build_request(call, "gpt")
    assert "reasoning_content" not in str(elsewhere.value)
    assert elsewhere.losses == (Loss("razonamiento de otro origen", Effect.CONTEXT),)


# --- Streaming


@pytest.mark.parametrize("seed", range(20))
def test_anthropic_stream_however_it_is_cut(seed: int) -> None:
    response = read(stream("anthropic_tools.sse"), messages.StreamDecoder(), seed)

    text, call = response.content
    assert text == Text("Okay, let's check the weather for San Francisco, CA:")
    assert isinstance(call, ToolCall)
    assert (call.id, call.name) == ("toolu_01T1x1fJ34qAmk2tNTrN7Up6", "get_weather")
    assert same_json(call.arguments, '{"location": "San Francisco, CA"}')
    assert response.stop is Stop.TOOL_CALLS
    assert (response.usage.input, response.usage.output) == (472, 89)


def test_anthropic_thinking_stream_keeps_the_signature() -> None:
    response = read(stream("anthropic_thinking.sse"), messages.StreamDecoder())

    sent: Any = to_anthropic(ask(Message("assistant", response.content))).value["messages"]
    thinking, text = sent[1]["content"]
    assert thinking["type"] == "thinking"
    assert thinking["thinking"].startswith("I need to plan a zero-downtime move")
    assert thinking["signature"] == "EqQBCgIYAhIM1gbcDa9GJwZA2b3hGgxBdjrkzLoky3dl1pkiMOYds..."
    assert text["text"].startswith("# No-downtime move")
    # El ejemplo publicado no trae consumo: es desconocido, no cero.
    assert response.usage == Usage()


@pytest.mark.parametrize("seed", range(20))
def test_gemini_stream_however_it_is_cut(seed: int) -> None:
    response = read(sse(GEMINI_STREAM), gemini.StreamDecoder(), seed)

    signature: Object = {"thoughtSignature": "U2lnbmF0dXJlQw=="}
    assert response.content == (
        Reasoning("Lo pienso.", {"gemini": {}}),
        Text("Hace sol ☀️."),
        Text("", {"gemini": signature}),
    )
    sent: Any = gemini.build_request(ask(Message("assistant", response.content))).value["contents"]
    assert sent[1]["parts"][-1] == {"text": "", **signature}


@pytest.mark.parametrize("seed", range(20))
def test_openai_interleaved_calls_however_they_are_cut(seed: int) -> None:
    data = sse(OPENAI_TOOLS_STREAM) + b"data: [DONE]\n\n"
    response = read(data, chat_completions.StreamDecoder(), seed)

    assert response.content == (
        ToolCall("call_1", "get_weather", '{"location":"París"}'),
        ToolCall("call_2", "get_weather", '{"location":"Londres"}'),
    )
    assert response.usage == Usage(input=82, cache_read=64, output=40, reasoning=20)


def test_published_streams_equal_their_whole_response() -> None:
    whole = messages.parse_response(published("anthropic_tools.json"))
    assert whole.stop is Stop.TOOL_CALLS
    assert read(stream("anthropic_text.sse"), messages.StreamDecoder()).content == (Text("Hello!"),)
    chunks = read(stream("openai_text.sse"), chat_completions.StreamDecoder())
    assert chunks.content == (Text("Hello"),)
    assert chunks.usage == Usage()


CUTS: list[tuple[bytes, Callable[[], Decoder]]] = [
    (stream("anthropic_tools.sse"), messages.StreamDecoder),
    (stream("openai_text.sse"), chat_completions.StreamDecoder),
    (sse(GEMINI_STREAM), gemini.StreamDecoder),
]


@pytest.mark.parametrize(("data", "decoder"), CUTS, ids=["anthropic", "openai", "gemini"])
def test_a_cut_is_never_taken_for_an_end(data: bytes, decoder: Callable[[], Decoder]) -> None:
    events = data.split(b"\n\n")[:-1]
    # Lo que va después de la señal de fin puede perderse sin que falte nada.
    last = next(
        i
        for i, event in enumerate(events)
        if b"message_stop" in event or b'"stop"' in event or b'"STOP"' in event
    )
    for kept in range(last):
        with pytest.raises(Interrupted):
            list(decode([b"\n\n".join([*events[:kept], b""])], decoder()))


@pytest.mark.parametrize(
    ("data", "decoder", "kind"),
    [
        (
            {"type": "error", "error": {"type": "overloaded_error", "message": "privado"}},
            messages.StreamDecoder(),
            "overloaded_error",
        ),
        (
            {"error": {"code": "rate_limit", "message": "privado"}},
            chat_completions.StreamDecoder(),
            "rate_limit",
        ),
        (
            {"error": {"code": 503, "status": "UNAVAILABLE", "message": "privado"}},
            gemini.StreamDecoder(),
            "UNAVAILABLE",
        ),
        (
            {"error": {"code": "clave sk-privado1\nregistro falso"}},
            chat_completions.StreamDecoder(),
            "desconocido",
        ),
        ({"type": "error", "error": {}}, messages.StreamDecoder(), "desconocido"),
    ],
)
def test_an_error_inside_a_stream(data: Object, decoder: Decoder, kind: str) -> None:
    with pytest.raises(UpstreamError) as error:
        decoder.feed(data)

    assert error.value.kind == kind
    assert "privado" not in str(error.value)


def test_silent_reasoning_still_shows_activity() -> None:
    decoder = messages.StreamDecoder()
    block: Object = {"type": "thinking", "thinking": "", "signature": ""}
    decoder.feed({"type": "content_block_start", "index": 0, "content_block": block})
    delta: Object = {"type": "thinking_delta", "thinking": ""}

    assert decoder.feed({"type": "content_block_delta", "index": 0, "delta": delta}) == [
        Heartbeat()
    ]
    assert decoder.feed({"type": "ping"}) == [Heartbeat()]
    assert decoder.feed({"type": "un_tipo_futuro"}) == []


# --- Consumo: los tres suman distinto y aquí quedan igual


def test_usage_means_the_same_everywhere() -> None:
    assert messages.parse_response(ANTHROPIC_HARD).usage == Usage(1110, 1000, 100, 50, 30)
    assert gemini.parse_response(GEMINI_HARD).usage == Usage(40, 16, None, 42, 30)
    assert chat_completions.parse_response(published("openai_text.json")).usage == Usage(
        19, 0, None, 10, 0
    )


# --- Cambiar de proveedor a mitad de una conversación con herramientas


def test_anthropic_turn_continues_on_the_others() -> None:
    call = follow(messages.parse_response(ANTHROPIC_HARD), result("toolu_1"), result("toolu_2"))
    lost = {
        Loss("razonamiento de otro origen", Effect.CONTEXT),
        Loss("bloque de otro origen", Effect.CONTEXT),
    }

    google, openai = gemini.build_request(call), chat_completions.build_request(call, "gpt")

    contents: Any = google.value["contents"]
    calls = [part for part in contents[1]["parts"] if "functionCall" in part]
    # Google exige una firma en la primera llamada, y documenta esta para historiales ajenos.
    assert calls[0]["thoughtSignature"] == "skip_thought_signature_validator"
    assert "thoughtSignature" not in calls[1]
    assert set(google.losses) == set(openai.losses) == lost
    for request in (google, openai):
        assert "EqQBCgIYAhIM1gbc" not in str(request.value)
        assert "EmwKAhgBEgy3" not in str(request.value)


def test_gemini_turn_continues_on_anthropic() -> None:
    call = follow(gemini.parse_response(GEMINI_HARD), result("fc1"), result("fc2"))

    request = to_anthropic(call)

    assert request.losses == (Loss("razonamiento de otro origen", Effect.CONTEXT),)
    assert [part["type"] for part in request.value["messages"][1]["content"]] == ["tool_use"] * 2
    assert "U2lnbmF0dXJl" not in str(request.value)


def test_a_finished_turn_needs_no_foreign_signature() -> None:
    call = follow(messages.parse_response(ANTHROPIC_HARD), result("toolu_1"), result("toolu_2"))
    later = Call(messages=(*call.messages, Message("user", (Text("Gracias"),))))

    assert "skip_thought" not in str(gemini.build_request(later).value)


def test_identifiers_are_adapted_the_same_way_in_call_and_result() -> None:
    response = Response("1", "m", (ToolCall("call:1/ñ", "get_weather", "{}"),), Stop.TOOL_CALLS)
    sent: Any = to_anthropic(follow(response, result("call:1/ñ"))).value["messages"]

    identifier = sent[1]["content"][0]["id"]
    assert identifier.startswith("kron_")
    assert sent[2]["content"][0]["tool_use_id"] == identifier


def test_gemini_calls_without_identifier_get_a_stable_one() -> None:
    call: Object = {"functionCall": {"name": "get_weather", "args": {}}}
    candidate: Object = {"finishReason": "STOP", "content": {"parts": [call, call]}}
    body: Object = {"responseId": "r", "candidates": [candidate]}

    first, again = gemini.parse_response(body), gemini.parse_response(body)

    ids = [block.id for block in first.content if isinstance(block, ToolCall)]
    assert first.content == again.content
    assert len(set(ids)) == 2
    sent: Any = gemini.build_request(follow(first, *map(result, ids))).value["contents"]
    assert "id" not in sent[1]["parts"][0]["functionCall"]
    assert "id" not in sent[2]["parts"][0]["functionResponse"]


# --- Lo que no cabe se dice


FULL = Call(
    messages=(
        Message("system", (Text("Sé breve"),)),
        Message("user", (Text("Mira"), PICTURE, Image(url="https://example.com/a.png"))),
        Message("assistant", (ToolCall("c1", "get_weather", "{}"),)),
        Message("tool", (ToolResult("c1", (Text("ver"), PICTURE), is_error=True),)),
        Message("system", (Text("Ahora en inglés"),)),
        Message("user", (Text("Sigue"),)),
    ),
    tools=(WEATHER,),
    tool_choice=ToolChoice("tool", "get_weather"),
    parallel_tool_calls=False,
    max_output_tokens=500,
    temperature=0.5,
    top_p=0.9,
    stop=("FIN",),
    seed=7,
    effort="minimal",
    show_reasoning=True,
    response_format=FORECAST,
)


def test_every_loss_of_a_full_request_is_declared() -> None:
    contract, context, style = Effect.CONTRACT, Effect.CONTEXT, Effect.STYLE

    assert set(chat_completions.build_request(FULL, "gpt").losses) == {
        Loss("imagen en el resultado de una herramienta", contract),
        Loss("marca de error de la herramienta", context),
        Loss("razonamiento visible", style),
    }
    assert set(to_anthropic(FULL).losses) == {
        Loss("posición de las instrucciones", contract),
        Loss("effort", style),
        Loss("temperature", style),
        Loss("top_p", style),
        Loss("seed", style),
        Loss("response_format.description", context),
    }
    assert set(gemini.build_request(FULL).losses) == {
        Loss("posición de las instrucciones", contract),
        Loss("imagen por dirección", contract),
        Loss("parallel_tool_calls", contract),
        Loss("strict", contract),
        Loss("response_format.description", context),
    }


@pytest.mark.parametrize("effort", [None, "none", "high"])
def test_a_schema_for_the_answer_reaches_each_provider(effort: Any) -> None:
    call = Call(ask().messages, effort=effort, response_format=JsonFormat(SCHEMA, "tiempo"))

    openai: Any = chat_completions.build_request(call, "gpt")
    claude, google = to_anthropic(call), gemini.build_request(call)

    assert openai.value["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "tiempo", "schema": SCHEMA},
    }
    config = claude.value["output_config"]
    assert config.pop("format") == {"type": "json_schema", "schema": SCHEMA}
    # El esfuerzo va en el mismo campo: ninguno pisa al otro.
    assert config == ({"effort": "high"} if effort == "high" else {})
    generation: Any = google.value["generationConfig"]
    assert generation["responseMimeType"] == "application/json"
    assert generation["responseJsonSchema"] == SCHEMA
    assert openai.losses == claude.losses == ()


def test_any_json_reaches_who_has_it() -> None:
    call = Call(ask().messages, response_format=JsonFormat())

    openai, google = chat_completions.build_request(call, "gpt"), gemini.build_request(call)

    assert openai.value["response_format"] == {"type": "json_object"}
    assert google.value["generationConfig"] == {"responseMimeType": "application/json"}
    assert openai.losses == google.losses == ()
    assert to_anthropic(call).losses == (Loss("json_object", Effect.CONTRACT),)


def test_anthropic_keeps_later_instructions_in_place_if_the_model_can() -> None:
    request = to_anthropic(FULL, system_messages=True)

    assert [message["role"] for message in request.value["messages"]] == [
        *("user", "assistant", "user", "system", "user"),
    ]
    assert request.value["system"] == [{"type": "text", "text": "Sé breve"}]
    assert Loss("posición de las instrucciones", Effect.CONTRACT) not in request.losses


def test_unknown_blocks_of_a_provider_are_declared() -> None:
    body: Object = {
        **ANTHROPIC_HARD,
        "content": [{"type": "server_tool_use", "id": "s", "name": "web_search", "input": {}}],
    }
    assert messages.parse_response(body).losses == (Loss("bloque server_tool_use", Effect.CONTEXT),)
    part: Object = {"executableCode": {"code": "1"}}
    google: Object = {"candidates": [{"finishReason": "STOP", "content": {"parts": [part]}}]}
    assert gemini.parse_response(google).losses == (Loss("parte executableCode", Effect.CONTEXT),)


@pytest.mark.parametrize("name", ["sk-abc123", "dos\nlíneas", "a" * 41, "abc123def"])
def test_a_strange_name_is_declared_without_repeating_it(name: str) -> None:
    entry: Object = {"type": "text", "text": "a", name: 1}
    message: Object = {"content": "a", name: 1}
    choice: Object = {"message": message, "finish_reason": "stop"}
    parts: Object = {"parts": [{name: 1}]}
    responses = (
        messages.parse_response({**ANTHROPIC_HARD, "content": [entry, {"type": name}]}),
        chat_completions.parse_response({"id": "1", "model": "m", "choices": [choice]}),
        gemini.parse_response({"candidates": [{"finishReason": "STOP", "content": parts}]}),
    )

    assert [[loss.what for loss in response.losses] for response in responses] == [
        ["text.desconocido", "bloque desconocido"],
        ["message.desconocido"],
        ["parte desconocido"],
    ]


def test_gemini_blocked_prompt_is_a_refusal() -> None:
    response = gemini.parse_response({"promptFeedback": {"blockReason": "SAFETY"}})

    assert (response.stop, response.content) == (Stop.REFUSED, ())


# --- Datos hostiles o rotos


def test_extensions_cannot_smuggle_fields() -> None:
    evil: Object = {"signature": "s", "type": "tool_use", "cache_control": {"type": "ephemeral"}}
    mine: Object = {"thoughtSignature": "s", "fileData": {"fileUri": "gs://privado"}}
    blocks = (
        Reasoning("r", {"anthropic": evil}),
        Text("t", {"gemini": mine}),
        Opaque("anthropic", {"type": "server_tool_use", "name": "code_execution"}),
        Opaque("anthropic", {"type": "redacted_thinking", "data": "d", "extra": 1}),
        Opaque("bedrock", {"type": "redacted_thinking", "data": "de otro"}),
    )
    call = ask(Message("assistant", blocks))

    sent: Any = to_anthropic(call).value["messages"]
    assert sent[1]["content"] == [
        {"type": "thinking", "thinking": "r", "signature": "s"},
        {"type": "text", "text": "t"},
        {"type": "redacted_thinking", "data": "d"},
    ]
    assert "privado" not in str(gemini.build_request(call).value)


@pytest.mark.parametrize("text", ["NaN", "[Infinity]", "1e999", "{", "[" * 100_000, "1" * 5000])
def test_hostile_json_is_rejected_without_repeating_it(text: str) -> None:
    with pytest.raises(Malformed) as error:
        loads(text, "sitio")

    assert str(error.value) == "sitio: se esperaba JSON válido"
    assert error.value.__cause__ is None


@pytest.mark.parametrize("body", [{}, {"id": 1}, {"id": "x", "model": "m", "content": "texto"}])
def test_a_response_of_another_shape_is_malformed(body: Object) -> None:
    with pytest.raises(Malformed):
        messages.parse_response(body)
    with pytest.raises(Malformed):
        chat_completions.parse_response(body)


def test_truncated_arguments_are_not_sent_to_who_needs_an_object() -> None:
    call = ask(Message("assistant", (ToolCall("c", "f", '{"a": '),)))

    with pytest.raises(Malformed):
        to_anthropic(call)
    with pytest.raises(Malformed):
        gemini.build_request(call)


@pytest.mark.parametrize("end", [b"\n", b"\r\n", b"\r"])
@pytest.mark.parametrize("seed", range(5))
def test_sse_line_endings(end: bytes, seed: int) -> None:
    data = end.join(
        [b": nota", b"event: x", b"data: ma\xc3\xb1ana", b"data:dos", b"", b"data: y", b"", b""]
    )
    parser = SSEParser()

    found = [event for piece in pieces(data + b": fin", seed) for event in parser.feed(piece)]
    # Byte a byte, un «\\r\\n» siempre queda partido.
    single = SSEParser()
    slowly = [event for byte in data + b": fin" for event in single.feed(bytes([byte]))]

    assert found == slowly == ["mañana\ndos", "y"]


def test_an_event_without_end_does_not_fill_the_memory() -> None:
    parser = SSEParser(max_event=1000)
    for _ in range(15):
        parser.feed(b"data: " + b"x" * 60 + b"\n")

    with pytest.raises(Malformed):
        parser.feed(b"data: " + b"x" * 200 + b"\n")
    with pytest.raises(Malformed):
        SSEParser(max_event=1000).feed(b"x" * 1001)


def test_a_lone_surrogate_can_be_sent() -> None:
    value: Json = as_object(loads(b'{"a": "\\ud83d"}', "a"), "a")
    assert wire(value) == b'{"a":"\\ud83d"}'
