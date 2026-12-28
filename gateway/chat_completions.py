"""La cara compatible con OpenAI: lo que envía y recibe la aplicación.

Es el espejo de ``providers.chat_completions``. Fuente: el esquema de
https://github.com/openai/openai-openapi (2.3.0), consultado el 2026-12-23.
"""

from typing import cast, get_args

from gateway.envelope import FIELD, pack, unpack
from protocol.events import BlockDelta, BlockStart, Collector, Event, Finished, Heartbeat, Started
from protocol.model import (
    Block,
    Call,
    Effect,
    Effort,
    Image,
    JsonFormat,
    Losses,
    Lossy,
    Message,
    Reasoning,
    Refusal,
    Response,
    Stop,
    Text,
    Tool,
    ToolCall,
    ToolChoice,
    ToolResult,
    Usage,
)
from protocol.reading import (
    Json,
    Malformed,
    Object,
    ProtocolError,
    as_bool,
    as_count,
    as_list,
    as_number,
    as_object,
    as_optional_text,
    as_text,
    label,
    wire,
)

STOPS = {
    Stop.END: "stop",
    Stop.LENGTH: "length",
    Stop.TOOL_CALLS: "tool_calls",
    Stop.REFUSED: "content_filter",
}
FIELDS = {
    *("model", "messages", "tools", "tool_choice", "parallel_tool_calls", "stop", "seed"),
    *("max_completion_tokens", "max_tokens", "temperature", "top_p", "reasoning_effort"),
    *("response_format", "stream", "stream_options"),
}
EFFORTS = get_args(Effort.__value__)


class Unsupported(ProtocolError):
    """Un campo que existe o podría existir y KronLLM no transporta. Nunca se ignora."""

    def __init__(self, param: str) -> None:
        super().__init__(f"{param}: no admitido")
        self.param = param


class Unfinished(ProtocolError):
    """La respuesta no terminó de una forma que Chat Completions sepa contar."""

    def __init__(self, stop: Stop) -> None:
        super().__init__(f"la respuesta terminó como «{stop}»")
        self.stop = stop


# --- Petición de la aplicación


def only(entry: Object, where: str, *known: str) -> None:
    for name, value in entry.items():
        if value is not None and name not in known:
            # El nombre lo escribió el cliente: pudo pegar ahí una clave o un prompt.
            raise Unsupported(f"{where}.{label(name)}" if where else label(name))


def _limit(body: Object) -> int | None:
    """El tope de salida. Dos valores distintos son un error: elegir uno gastaría de más."""
    names = ("max_completion_tokens", "max_tokens")
    found = {value for name in names if (value := as_count(body.get(name), name)) is not None}
    if len(found) > 1:
        raise Malformed("max_tokens", "el mismo valor que en max_completion_tokens")
    limit = found.pop() if found else None
    if limit == 0:
        raise Malformed("max_completion_tokens", "al menos 1")
    return limit


def _between(body: Object, name: str, top: float) -> float | None:
    value = as_number(body.get(name), name)
    if value is not None and not 0 <= value <= top:
        raise Malformed(name, f"un número entre 0 y {top:g}")
    return value


def wants_usage(body: Object) -> bool:
    """Si la aplicación pidió el consumo al final del stream: ``StreamEncoder(include_usage=)``."""
    if (value := body.get("stream_options")) is None:
        return False
    options = as_object(value, "stream_options")
    only(options, "stream_options", "include_usage")
    return as_bool(options.get("include_usage"), "stream_options.include_usage") or False


def parse_request(body: Object) -> tuple[str, Lossy[Call]]:
    """El modelo pedido y la llamada canónica."""
    only(body, "", *FIELDS)
    if wants_usage(body) and not body.get("stream"):
        raise Malformed("stream_options", "que se pida con stream")
    losses = Losses()
    entries = as_list(body.get("messages"), "messages")
    if not entries:
        raise Malformed("messages", "al menos un mensaje")
    effort = as_optional_text(body.get("reasoning_effort"), "reasoning_effort")
    if effort is not None and effort not in EFFORTS:
        raise Malformed("reasoning_effort", "un valor conocido")
    call = Call(
        messages=tuple(
            _message(as_object(entry, "messages"), f"messages[{i}]", losses)
            for i, entry in enumerate(entries)
        ),
        tools=tuple(
            _tool(as_object(tool, "tools")) for tool in as_list(body.get("tools"), "tools")
        ),
        tool_choice=_tool_choice(body.get("tool_choice")),
        parallel_tool_calls=as_bool(body.get("parallel_tool_calls"), "parallel_tool_calls"),
        max_output_tokens=_limit(body),
        temperature=_between(body, "temperature", 2),
        top_p=_between(body, "top_p", 1),
        stop=_stop(body.get("stop")),
        seed=_seed(body.get("seed")),
        effort=cast(Effort | None, effort),
        response_format=_format(body.get("response_format")),
        stream=as_bool(body.get("stream"), "stream") or False,
    )
    return as_text(body.get("model"), "model"), Lossy(call, tuple(losses))


def _seed(value: Json) -> int | None:
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    raise Malformed("seed", "un entero")


def _stop(value: Json) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    return tuple(as_text(item, "stop") for item in as_list(value, "stop"))


def _tool(entry: Object) -> Tool:
    if entry.get("type") != "function":
        raise Unsupported("tools.type")
    only(entry, "tools", "type", "function")
    function = as_object(entry.get("function"), "tools.function")
    only(function, "tools.function", "name", "description", "parameters", "strict")
    parameters = function.get("parameters")
    return Tool(
        as_text(function.get("name"), "tools.function.name"),
        as_optional_text(function.get("description"), "tools.function.description"),
        None if parameters is None else as_object(parameters, "tools.function.parameters"),
        as_bool(function.get("strict"), "tools.function.strict"),
    )


def _tool_choice(value: Json) -> ToolChoice | None:
    match value:
        case None:
            return None
        case "auto" | "none" | "required":
            return ToolChoice(value)
        case {"type": "function", "function": {"name": str(name)}}:
            return ToolChoice("tool", name)
    raise Unsupported("tool_choice")


def _format(value: Json) -> JsonFormat | None:
    if value is None:
        return None
    where = "response_format"
    entry = as_object(value, where)
    match entry.get("type"):
        case "text":  # lo que se hace sin pedir nada
            only(entry, where, "type")
            return None
        case "json_object":
            only(entry, where, "type")
            return JsonFormat()
        case "json_schema":
            only(entry, where, "type", "json_schema")
            where = f"{where}.json_schema"
            wanted = as_object(entry.get("json_schema"), where)
            only(wanted, where, "name", "description", "schema", "strict")
            return JsonFormat(
                # OpenAI no lo exige, pero sin él Ollama respondería texto sin avisar.
                as_object(wanted.get("schema"), f"{where}.schema"),
                as_text(wanted.get("name"), f"{where}.name"),
                as_optional_text(wanted.get("description"), f"{where}.description"),
                as_bool(wanted.get("strict"), f"{where}.strict"),
            )
    raise Unsupported(f"{where}.type")


def _message(entry: Object, where: str, losses: Losses) -> Message:
    match entry.get("role"):
        case "system" | "developer":
            only(entry, where, "role", "content")
            return Message("system", _texts(entry.get("content"), where))
        case "user":
            only(entry, where, "role", "content")
            return Message("user", _parts(entry.get("content"), where))
        case "tool":
            only(entry, where, "role", "content", "tool_call_id")
            call_id = as_text(entry.get("tool_call_id"), f"{where}.tool_call_id")
            return Message("tool", (ToolResult(call_id, _texts(entry.get("content"), where)),))
        case "assistant":
            return Message("assistant", _assistant(entry, where, losses))
    raise Malformed(f"{where}.role", "un papel conocido")


def _parts(value: Json, where: str) -> tuple[Text | Image, ...]:
    if isinstance(value, str):
        return (Text(value),)
    parts: list[Text | Image] = []
    for item in as_list(value, f"{where}.content"):
        part = as_object(item, f"{where}.content")
        match part.get("type"):
            case "text":
                only(part, f"{where}.content", "type", "text")
                parts.append(Text(as_text(part.get("text"), f"{where}.content.text")))
            case "image_url":
                only(part, f"{where}.content", "type", "image_url")
                image = as_object(part.get("image_url"), f"{where}.content.image_url")
                parts.append(_image(image, f"{where}.content.image_url"))
            case _:
                raise Unsupported(f"{where}.content.type")
    return tuple(parts)


def _texts(value: Json, where: str) -> tuple[Text, ...]:
    parts = _parts(value, where)
    texts = tuple(part for part in parts if isinstance(part, Text))
    if len(texts) != len(parts):
        raise Malformed(f"{where}.content", "solo texto")
    return texts


def _image(image: Object, where: str) -> Image:
    only(image, where, "url", "detail")
    url = as_text(image.get("url"), f"{where}.url")
    detail = as_optional_text(image.get("detail"), f"{where}.detail")
    if not url.startswith("data:"):
        if not url.startswith("https://"):
            raise Malformed(f"{where}.url", "https o data")
        return Image(url=url, detail=detail)
    head, comma, data = url.removeprefix("data:").partition(",")
    media_type, _, encoding = head.partition(";")
    if not comma or encoding != "base64" or not media_type.startswith("image/"):
        raise Malformed(f"{where}.url", "una imagen en base64")
    return Image(media_type=media_type, data=data, detail=detail)


def _assistant(entry: Object, where: str, losses: Losses) -> tuple[Block, ...]:
    only(entry, where, "role", "content", "refusal", "tool_calls", FIELD)
    text = "".join(part.text for part in _texts(entry.get("content"), where))
    calls = [
        _call(as_object(item, f"{where}.tool_calls"), f"{where}.tool_calls")
        for item in as_list(entry.get("tool_calls"), f"{where}.tool_calls")
    ]
    refusal = as_optional_text(entry.get("refusal"), f"{where}.refusal")
    if entry.get(FIELD) is not None:
        if (blocks := unpack(entry[FIELD], text, calls)) is not None:
            return (*blocks, Refusal(refusal)) if refusal else blocks
        losses.add("razonamiento anterior: el mensaje cambió", Effect.CONTEXT)
    plain: list[Block] = [Text(text)] if text else []
    return (*plain, *([Refusal(refusal)] if refusal else []), *calls)


def _call(entry: Object, where: str) -> ToolCall:
    if entry.get("type") != "function":
        raise Unsupported(f"{where}.type")
    function = as_object(entry.get("function"), f"{where}.function")
    return ToolCall(
        as_text(entry.get("id"), f"{where}.id"),
        as_text(function.get("name"), f"{where}.function.name"),
        as_text(function.get("arguments"), f"{where}.function.arguments"),
    )


# --- Respuesta a la aplicación


def _usage(usage: Usage) -> Object | None:
    """``None`` si el proveedor no informó: un cero mentiría."""
    if usage.input is None or usage.output is None:
        return None
    built: Object = {
        "prompt_tokens": usage.input,
        "completion_tokens": usage.output,
        "total_tokens": usage.input + usage.output,
    }
    prompt = {"cached_tokens": usage.cache_read, "cache_write_tokens": usage.cache_write}
    completion = {"reasoning_tokens": usage.reasoning}
    for name, details in (
        ("prompt_tokens_details", prompt),
        ("completion_tokens_details", completion),
    ):
        if known := {key: value for key, value in details.items() if value is not None}:
            built[name] = dict[str, Json](known)
    return built


def _finish(stop: Stop) -> str:
    if stop not in STOPS:
        raise Unfinished(stop)
    return STOPS[stop]


def _check(content: tuple[Block, ...]) -> None:
    if any(isinstance(block, Image) for block in content):
        raise Unsupported("imagen en la respuesta")


def _tool_call(call: ToolCall) -> Object:
    function: Object = {"name": call.name, "arguments": call.arguments}
    return {"id": call.id, "type": "function", "function": function}


def build_response(response: Response, model: str, created: int) -> Object:
    _check(response.content)
    texts = [block.text for block in response.content if isinstance(block, Text)]
    refusals = [block.text for block in response.content if isinstance(block, Refusal)]
    message: Object = {
        "role": "assistant",
        "content": "".join(texts) or None,
        "refusal": "".join(refusals) or None,
    }
    if calls := [_tool_call(block) for block in response.content if isinstance(block, ToolCall)]:
        message["tool_calls"] = list[Json](calls)
    if envelope := pack(response.content):
        message[FIELD] = envelope
    choice: Object = {
        "index": 0,
        "message": message,
        "logprobs": None,
        "finish_reason": _finish(response.stop),
    }
    built: Object = {
        "id": response.id,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [choice],
    }
    if usage := _usage(response.usage):
        built["usage"] = usage
    return built


ALIVE = b": sigue\n\n"
DONE = b"data: [DONE]\n\n"


class StreamEncoder:
    """Eventos canónicos a SSE de Chat Completions."""

    def __init__(self, model: str, created: int, *, include_usage: bool = False) -> None:
        self._base: Object = {
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
        }
        self._include_usage = include_usage
        self._collector = Collector()
        self._blocks: dict[int, Block] = {}
        self._calls: dict[int, int] = {}

    def feed(self, event: Event) -> bytes:
        self._collector.add(event)
        match event:
            case Started(identifier):
                self._base["id"] = identifier
                return self._delta({"role": "assistant", "content": ""})
            case BlockStart(index, block):
                _check((block,))
                self._blocks[index] = block
                if isinstance(block, ToolCall):
                    number = self._calls[index] = len(self._calls)
                    entry: Object = {"index": number, **_tool_call(block)}
                    return self._delta({"tool_calls": [entry]})
                return ALIVE
            case BlockDelta(index, text):
                return self._grow(index, text)
            case Finished():
                return self._end()
            case Heartbeat():
                return ALIVE
        return b""

    def _grow(self, index: int, text: str) -> bytes:
        match self._blocks[index]:
            case Text():
                return self._delta({"content": text})
            case Refusal():
                return self._delta({"refusal": text})
            case ToolCall():
                function: Object = {"arguments": text}
                entry: Object = {"index": self._calls[index], "function": function}
                return self._delta({"tool_calls": [entry]})
            case Reasoning():
                # No cabe en el protocolo, pero quien espera debe saber que hay actividad.
                return ALIVE
        return b""

    def _end(self) -> bytes:
        response = self._collector.response()
        envelope = pack(response.content)
        delta: Object = {FIELD: envelope} if envelope else {}
        sent = self._delta(delta, _finish(response.stop))
        if self._include_usage:
            usage = _usage(response.usage)
            sent += _event({**self._base, "choices": [], "usage": usage})
        return sent + DONE

    def _delta(self, delta: Object, finish: str | None = None) -> bytes:
        choice: Object = {"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish}
        return _event({**self._base, "choices": [choice]})


def _event(data: Object) -> bytes:
    return b"data: " + wire(data) + b"\n\n"
