"""Respuestas de proveedores para las pruebas del modelo canónico.

``tests/published`` son los ejemplos **que publica cada proveedor**, copiados tal cual el
2026-12-23. **No son respuestas grabadas**: eso exige cuentas de prueba (P-04).

- ``anthropic_*``: https://platform.claude.com/docs/en/build-with-claude/streaming y
  https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls
- ``openai_*``: ejemplos del esquema https://github.com/openai/openai-openapi (2.3.0)

Los de aquí abajo se **construyeron** con el esquema de cada uno, porque no publican ese caso.
"""

import json
import random
from collections.abc import Iterable, Iterator
from pathlib import Path

from protocol.model import Call, Image, JsonFormat, Message, Response, Text, Tool, ToolResult
from protocol.reading import Json, Object, as_object, dumps, loads

PUBLISHED = Path(__file__).parent / "published"
PIXEL = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
WEATHER = Tool(
    "get_weather",
    "Tiempo actual en un lugar",
    {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]},
)

SCHEMA: Object = {
    "type": "object",
    "properties": {"zona": {"type": "string"}, "grados": {"type": "number"}},
    "required": ["zona", "grados"],
    "additionalProperties": False,
}
FORECAST = JsonFormat(SCHEMA, "tiempo", "El tiempo en un lugar", strict=True)


def published(name: str) -> Object:
    return as_object(loads((PUBLISHED / name).read_bytes(), name), name)


def stream(name: str) -> bytes:
    return (PUBLISHED / name).read_bytes()


def sse(events: Iterable[Json]) -> bytes:
    return b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)


def pieces(data: bytes, seed: int) -> Iterator[bytes]:
    """Los mismos bytes cortados al azar, también a mitad de una letra."""
    source = random.Random(seed)  # noqa: S311
    while data:
        size = source.randint(1, 40)
        yield data[:size]
        data = data[size:]


def ask(*messages: Message) -> Call:
    return Call(messages=(Message("user", (Text("¿Qué tiempo hace?"),)), *messages))


def follow(response: Response, *results: ToolResult) -> Call:
    """La petición siguiente de quien ejecuta herramientas: respuesta intacta y resultados."""
    call = ask(Message("assistant", response.content), Message("tool", results))
    return Call(messages=call.messages, tools=(WEATHER,))


def result(call_id: str, text: str = "15 °C", *, is_error: bool = False) -> ToolResult:
    return ToolResult(call_id, (Text(text),), is_error)


PICTURE = Image(media_type="image/gif", data=PIXEL)

# Razonamiento, bloque oculto y dos herramientas: lo más difícil de devolver a Anthropic.
ANTHROPIC_HARD: Object = {
    "id": "msg_1",
    "model": "claude-opus-5-6",
    "role": "assistant",
    "type": "message",
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "content": [
        {"type": "thinking", "thinking": "", "signature": "EqQBCgIYAhIM1gbc+/="},
        {"type": "redacted_thinking", "data": "EmwKAhgBEgy3va3pzix/LafPsn4a"},
        {"type": "text", "text": "Miro París y Londres 🌦️.", "citations": None},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "get_weather",
            "input": {"location": "París"},
        },
        {"type": "tool_use", "id": "toolu_2", "name": "get_weather", "input": {}},
    ],
    "usage": {
        "input_tokens": 10,
        "cache_creation_input_tokens": 100,
        "cache_read_input_tokens": 1000,
        "output_tokens": 50,
        "output_tokens_details": {"thinking_tokens": 30},
    },
}

# Llamadas en paralelo: la firma solo va en la primera, y hay que devolverla en ese sitio.
GEMINI_HARD: Object = {
    "responseId": "resp-1",
    "modelVersion": "gemini-helium",
    "candidates": [
        {
            "index": 0,
            "finishReason": "STOP",
            "content": {
                "role": "model",
                "parts": [
                    {"text": "Comparo las dos ciudades.", "thought": True},
                    {
                        "functionCall": {
                            "id": "fc1",
                            "name": "get_weather",
                            "args": {"location": "París"},
                        },
                        "thoughtSignature": "U2lnbmF0dXJlQQ==",
                    },
                    {
                        "functionCall": {
                            "id": "fc2",
                            "name": "get_weather",
                            "args": {"location": "Londres"},
                        }
                    },
                ],
            },
        }
    ],
    "usageMetadata": {
        "promptTokenCount": 40,
        "cachedContentTokenCount": 16,
        "candidatesTokenCount": 12,
        "thoughtsTokenCount": 30,
        "totalTokenCount": 82,
    },
}


def _gemini(parts: list[Json], **extra: Json) -> Object:
    base: Object = {"responseId": "resp-2", "modelVersion": "gemini-helium"}
    candidate: Object = {"index": 0, "content": {"role": "model", "parts": parts}, **extra}
    return {**base, "candidates": [candidate]}


# Según Google, al terminar sin herramientas la firma puede llegar en un texto vacío.
GEMINI_STREAM: list[Json] = [
    _gemini([{"text": "Lo", "thought": True}]),
    _gemini([{"text": " pienso.", "thought": True}]),
    _gemini([{"text": "Hace "}]),
    _gemini([{"text": "sol ☀️."}]),
    {
        **_gemini([{"text": "", "thoughtSignature": "U2lnbmF0dXJlQw=="}], finishReason="STOP"),
        "usageMetadata": {
            "promptTokenCount": 4,
            "candidatesTokenCount": 6,
            "thoughtsTokenCount": 9,
            "totalTokenCount": 19,
        },
    },
]


def _chunk(delta: Object, finish: str | None = None) -> Object:
    base: Object = {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 0}
    choice: Object = {"index": 0, "delta": delta, "finish_reason": finish}
    return {**base, "model": "gpt-6-luna", "choices": [choice]}


def _calls(*calls: Object) -> Object:
    return _chunk({"tool_calls": list[Json](calls)})


def _open(index: int, call_id: str) -> Object:
    function: Object = {"name": "get_weather", "arguments": ""}
    return {"index": index, "id": call_id, "type": "function", "function": function}


def _more(index: int, arguments: str) -> Object:
    return {"index": index, "function": {"arguments": arguments}}


# Dos llamadas con sus argumentos entrelazados, y el consumo después del final.
OPENAI_TOOLS_STREAM: list[Json] = [
    _chunk({"role": "assistant", "content": None}),
    _calls(_open(0, "call_1")),
    _calls(_more(0, '{"location":')),
    _calls(_open(1, "call_2")),
    _calls(_more(1, '{"location":"Lon'), _more(0, '"París"}')),
    _calls(_more(1, 'dres"}')),
    _chunk({}, "tool_calls"),
    {
        **_chunk({}),
        "choices": [],
        "usage": {
            "prompt_tokens": 82,
            "completion_tokens": 40,
            "total_tokens": 122,
            "prompt_tokens_details": {"cached_tokens": 64},
            "completion_tokens_details": {"reasoning_tokens": 20},
        },
    },
]


def same_json(left: str, right: str) -> bool:
    return dumps(loads(left, "a")) == dumps(loads(right, "b"))
