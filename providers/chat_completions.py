"""OpenAI Chat Completions y sus compatibles.

Fuentes, consultadas el 2026-12-23: el esquema de https://github.com/openai/openai-openapi (2.3.0);
para el razonamiento visible, que OpenAI no ofrece en este protocolo, DeepSeek
(https://api-docs.deepseek.com/guides/thinking_mode) y vLLM
(https://github.com/vllm-project/vllm/blob/main/docs/features/reasoning_outputs.md).
"""

from dataclasses import dataclass

from protocol.events import (
    BlockDelta,
    BlockEnd,
    BlockStart,
    Event,
    Finished,
    Heartbeat,
    Interrupted,
    Started,
    UpstreamError,
)
from protocol.model import (
    Block,
    Call,
    Effect,
    Extensions,
    Image,
    JsonFormat,
    Losses,
    Lossy,
    Message,
    Opaque,
    Reasoning,
    Refusal,
    Response,
    Stop,
    Text,
    Tool,
    ToolCall,
    ToolResult,
    Usage,
    finished,
)
from protocol.reading import (
    Json,
    Malformed,
    Object,
    as_count,
    as_list,
    as_object,
    as_optional_text,
    as_text,
    label,
)


@dataclass(frozen=True, slots=True)
class Dialect:
    """En qué se aparta un compatible. ``reasoning_field`` es ``None`` si no enseña razonamiento."""

    origin: str = "openai"
    reasoning_field: str | None = None
    max_tokens_field: str = "max_completion_tokens"
    seed_field: str = "seed"
    dimensions_field: str = "dimensions"
    # Lo que acepta sin hacerle caso: ``tool_choice``, ``parallel_tool_calls``, ``strict``,
    # ``image_url``, ``detail``, ``dimensions``, ``json_schema`` o ``response_format.description``.
    # Se declara antes de enviar.
    ignores: frozenset[str] = frozenset()
    # Si un esquema para la respuesta puede ir con streaming o con herramientas.
    schema_combines: bool = True
    base64_vectors: bool = True
    # Si hay que pedirle el consumo de un stream; con ``False``, lo da sin pedirlo.
    asks_stream_usage: bool = True


OPENAI = Dialect()

STOPS = {
    "stop": Stop.END,
    "length": Stop.LENGTH,
    "tool_calls": Stop.TOOL_CALLS,
    "content_filter": Stop.REFUSED,
}
READ = {"role", "content", "refusal", "tool_calls"}


# --- Hacia el proveedor


def build_request(call: Call, model: str, dialect: Dialect = OPENAI) -> Lossy[Object]:
    losses = Losses()
    messages: list[Json] = []
    for message in call.messages:
        messages += _message(message, dialect, losses)
    body: Object = {"model": model, "messages": messages}
    if call.tools:
        body |= _tools(call, dialect, losses)
    if call.response_format:
        body["response_format"] = _format(call.response_format, call, dialect, losses)
    options: Object = {
        dialect.max_tokens_field: call.max_output_tokens,
        "temperature": call.temperature,
        "top_p": call.top_p,
        "stop": list(call.stop) or None,
        dialect.seed_field: call.seed,
        "reasoning_effort": call.effort,
    }
    body |= {name: value for name, value in options.items() if value is not None}
    if call.show_reasoning and dialect.reasoning_field is None:
        losses.add("razonamiento visible", Effect.STYLE)
    if call.stream:
        body["stream"] = True
        if dialect.asks_stream_usage:
            # Sin esto, un stream no dice cuánto se consumió.
            body["stream_options"] = {"include_usage": True}
    return Lossy(body, tuple(losses))


def _tools(call: Call, dialect: Dialect, losses: Losses) -> Object:
    choice, ignores = call.tool_choice, dialect.ignores
    if choice and choice.mode != "auto" and "tool_choice" in ignores:
        if choice.mode == "none":
            # Sin ellas seguro que no las llama, aunque tampoco sabe que existen.
            losses.add("tools", Effect.CONTEXT)
            return {}
        losses.add("tool_choice", Effect.CONTRACT)
    if any(tool.strict for tool in call.tools) and "strict" in ignores:
        losses.add("strict", Effect.CONTRACT)
    if call.parallel_tool_calls is False and "parallel_tool_calls" in ignores:
        losses.add("parallel_tool_calls", Effect.CONTRACT)
    body: Object = {"tools": [_tool(tool) for tool in call.tools]}
    if choice:
        named: Object = {"type": "function", "function": {"name": choice.name}}
        body["tool_choice"] = named if choice.mode == "tool" else choice.mode
    if call.parallel_tool_calls is not None:
        body["parallel_tool_calls"] = call.parallel_tool_calls
    return {name: value for name, value in body.items() if name not in ignores}


def _tool(tool: Tool) -> Object:
    function: Object = {"name": tool.name}
    for name, value in (
        ("description", tool.description),
        ("parameters", tool.parameters),
        ("strict", tool.strict),
    ):
        if value is not None:
            function[name] = value
    return {"type": "function", "function": function}


def _format(wanted: JsonFormat, call: Call, dialect: Dialect, losses: Losses) -> Object:
    if wanted.schema is None:
        return {"type": "json_object"}
    if "json_schema" in dialect.ignores:
        # JSON sí, pero sin la forma pedida.
        losses.add("json_schema", Effect.CONTRACT)
        return {"type": "json_object"}
    if call.stream and not dialect.schema_combines:
        losses.add("json_schema con streaming", Effect.CONTRACT)
    if call.tools and not dialect.schema_combines:
        losses.add("json_schema con herramientas", Effect.CONTRACT)
    fields: Object = {
        "name": wanted.name,
        "description": wanted.description,
        "schema": wanted.schema,
        "strict": wanted.strict,
    }
    if wanted.description is not None and "response_format.description" in dialect.ignores:
        losses.add("response_format.description", Effect.CONTEXT)
        del fields["description"]
    known: Object = {name: value for name, value in fields.items() if value is not None}
    return {"type": "json_schema", "json_schema": known}


def _message(message: Message, dialect: Dialect, losses: Losses) -> list[Json]:
    match message.role:
        case "assistant":
            return [_assistant(message, dialect, losses)]
        case "tool":
            return [_result(item, losses) for item in message.content]
        case role:
            return [{"role": role, "content": _content(message.content, dialect, losses)}]


def _content(blocks: tuple[Block, ...], dialect: Dialect, losses: Losses) -> Json:
    if all(isinstance(block, Text) for block in blocks):
        return "".join(block.text for block in blocks if isinstance(block, Text))
    parts: list[Json] = []
    for block in blocks:
        match block:
            case Text(text):
                parts.append({"type": "text", "text": text})
            case Image():
                if block.url and "image_url" in dialect.ignores:
                    losses.add("imagen por dirección", Effect.CONTRACT)
                url = block.url or f"data:{block.media_type};base64,{block.data}"
                image: Object = {"url": url}
                if block.detail is not None and "detail" in dialect.ignores:
                    losses.add("detail", Effect.STYLE)
                elif block.detail is not None:
                    image["detail"] = block.detail
                parts.append({"type": "image_url", "image_url": image})
            case _:
                losses.add("bloque de otro origen", Effect.CONTEXT)
    return parts


def _result(block: Block, losses: Losses) -> Object:
    if not isinstance(block, ToolResult):
        raise Malformed("messages", "un resultado de herramienta")
    if any(isinstance(item, Image) for item in block.content):
        losses.add("imagen en el resultado de una herramienta", Effect.CONTRACT)
    if block.is_error:
        losses.add("marca de error de la herramienta", Effect.CONTEXT)
    text = "".join(item.text for item in block.content if isinstance(item, Text))
    return {"role": "tool", "tool_call_id": block.call_id, "content": text}


def _assistant(message: Message, dialect: Dialect, losses: Losses) -> Object:
    texts: list[str] = []
    refusals: list[str] = []
    reasoning: list[str] = []
    calls: list[Json] = []
    for block in message.content:
        match block:
            case Text(text):
                if text and calls:
                    losses.add("orden entre texto y herramientas", Effect.STYLE)
                texts.append(text)
            case Refusal(text):
                refusals.append(text)
            case ToolCall(call_id, name, arguments):
                function: Object = {"name": name, "arguments": arguments}
                calls.append({"id": call_id, "type": "function", "function": function})
            case Reasoning(text, extensions) if dialect.origin in extensions:
                reasoning.append(text)
            case Reasoning():
                losses.add("razonamiento de otro origen", Effect.CONTEXT)
            case Image():
                losses.add("imagen del asistente", Effect.CONTEXT)
            case Opaque() | ToolResult():
                losses.add("bloque de otro origen", Effect.CONTEXT)
    built: Object = {"role": "assistant", "content": "".join(texts) or None}
    if refusals:
        built["refusal"] = "".join(refusals)
    if calls:
        built["tool_calls"] = calls
    if reasoning and dialect.reasoning_field:
        built[dialect.reasoning_field] = "".join(reasoning)
    return built


# --- Desde el proveedor


def _usage(raw: Json) -> Usage:
    usage = as_object(raw or {}, "usage")
    prompt = as_object(usage.get("prompt_tokens_details") or {}, "usage.prompt_tokens_details")
    details = usage.get("completion_tokens_details") or {}
    completion = as_object(details, "usage.completion_tokens_details")
    return Usage(
        input=as_count(usage.get("prompt_tokens"), "usage.prompt_tokens"),
        cache_read=as_count(prompt.get("cached_tokens"), "usage.cached_tokens"),
        cache_write=as_count(prompt.get("cache_write_tokens"), "usage.cache_write_tokens"),
        output=as_count(usage.get("completion_tokens"), "usage.completion_tokens"),
        reasoning=as_count(completion.get("reasoning_tokens"), "usage.reasoning_tokens"),
    )


def _unread(message: Object, dialect: Dialect, losses: Losses) -> None:
    for name, value in message.items():
        if value and name not in READ and name != dialect.reasoning_field:
            losses.add(f"message.{label(name)}", Effect.CONTEXT)


def _first(body: Object) -> Object | None:
    choices = as_list(body.get("choices"), "choices")
    return as_object(choices[0], "choices") if choices else None


def parse_response(body: Object, dialect: Dialect = OPENAI) -> Response:
    losses = Losses()
    choice = as_object(_first(body), "choices")
    message = as_object(choice.get("message"), "message")
    content: list[Block] = []
    if dialect.reasoning_field and message.get(dialect.reasoning_field):
        text = as_text(message[dialect.reasoning_field], "message.reasoning")
        content.append(Reasoning(text, {dialect.origin: {}}))
    if text := as_optional_text(message.get("content"), "message.content") or "":
        content.append(Text(text))
    if text := as_optional_text(message.get("refusal"), "message.refusal") or "":
        content.append(Refusal(text))
    for entry in as_list(message.get("tool_calls"), "message.tool_calls"):
        call = as_object(entry, "message.tool_calls")
        if call.get("type", "function") != "function":
            raise Malformed("message.tool_calls", "una función")
        function = as_object(call.get("function"), "function")
        content.append(
            ToolCall(
                as_text(call.get("id"), "tool_calls.id"),
                as_text(function.get("name"), "function.name"),
                as_text(function.get("arguments"), "function.arguments"),
            )
        )
    _unread(message, dialect, losses)
    raw = as_optional_text(choice.get("finish_reason"), "finish_reason")
    blocks = tuple(content)
    return Response(
        as_text(body.get("id"), "id"),
        as_text(body.get("model"), "model"),
        blocks,
        finished(STOPS.get(raw or "", Stop.OTHER), blocks),
        raw,
        _usage(body.get("usage")),
        tuple(losses),
    )


class StreamDecoder:
    def __init__(self, dialect: Dialect = OPENAI) -> None:
        self._dialect = dialect
        self._losses = Losses()
        self._started = False
        self._raw_stop: str | None = None
        self._usage = Usage()
        # Aquí los bloques no tienen índice: se numeran por orden de aparición.
        self._blocks: dict[str, int] = {}

    def feed(self, data: Object) -> list[Event]:
        extra = as_object(data.get("x_groq") or {}, "x_groq")
        if failure := data.get("error") or extra.get("error"):
            # Ollama y Groq pueden dar solo un texto, que no se guarda.
            named = failure if isinstance(failure, dict) else {}
            raise UpstreamError(named.get("code") or named.get("type"))
        events: list[Event] = []
        if not self._started:
            self._started = True
            name = as_text(data.get("model"), "model")
            events.append(Started(as_text(data.get("id"), "id"), name))
        if usage := data.get("usage") or extra.get("usage"):
            self._usage = _usage(usage)
        if (choice := _first(data)) is not None:
            events += self._delta(as_object(choice.get("delta") or {}, "delta"))
            raw = as_optional_text(choice.get("finish_reason"), "finish_reason")
            self._raw_stop = raw or self._raw_stop
        return events or [Heartbeat()]

    def close(self) -> list[Event]:
        if self._raw_stop is None:
            raise Interrupted
        reasoning = self._blocks.get("reasoning")
        mine: Extensions = {self._dialect.origin: {}}
        ends = [BlockEnd(i, mine if i == reasoning else {}) for i in self._blocks.values()]
        stop = STOPS.get(self._raw_stop, Stop.OTHER)
        return [*ends, Finished(stop, self._raw_stop, self._usage, tuple(self._losses))]

    def _delta(self, delta: Object) -> list[Event]:
        events: list[Event] = []
        if field := self._dialect.reasoning_field:
            events += self._grow("reasoning", Reasoning(""), delta.get(field))
        events += self._grow("content", Text(""), delta.get("content"))
        events += self._grow("refusal", Refusal(""), delta.get("refusal"))
        for entry in as_list(delta.get("tool_calls"), "delta.tool_calls"):
            events += self._tool_call(as_object(entry, "delta.tool_calls"))
        _unread(delta, self._dialect, self._losses)
        return events

    def _tool_call(self, call: Object) -> list[Event]:
        key = f"tool {as_count(call.get('index'), 'tool_calls.index')}"
        function = as_object(call.get("function") or {}, "function")
        empty: Block = Text("")
        if key not in self._blocks:
            name = as_text(function.get("name"), "function.name")
            empty = ToolCall(as_text(call.get("id"), "tool_calls.id"), name, "")
            opened = self._open(key, empty)
            return [opened, *self._grow(key, empty, function.get("arguments"))]
        return self._grow(key, empty, function.get("arguments"))

    def _open(self, key: str, empty: Block) -> Event:
        index = self._blocks[key] = len(self._blocks)
        return BlockStart(index, empty)

    def _grow(self, key: str, empty: Block, value: Json) -> list[Event]:
        text = as_optional_text(value, "delta") or ""
        if not text:
            return []
        opened = [] if key in self._blocks else [self._open(key, empty)]
        return [*opened, BlockDelta(self._blocks[key], text)]
