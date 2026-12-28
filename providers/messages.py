"""Anthropic Messages, versión de la API ``2026-10-21``.

Fuentes: https://platform.claude.com/docs/en/api/messages/create, consultada el 2026-12-23, y
https://platform.claude.com/docs/en/build-with-claude/structured-outputs, el 2026-12-28.
"""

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
    Object,
    as_count,
    as_list,
    as_object,
    as_optional_text,
    as_text,
    dumps,
    label,
    loads,
)
from providers.ids import safe

ORIGIN = "anthropic"

# Lo que se conserva de cada bloque para devolverlo. Una lista cerrada: las extensiones pasan por
# manos del cliente, y no deben servir para colar campos en la petición (ADR-19).
KEPT = {
    "text": ("citations",),
    "thinking": ("signature",),
    "tool_use": ("caller", "toolset_name"),
}
WHOLE = {"redacted_thinking": ("data",)}
BLOCK_FIELDS = {"text": {"text"}, "thinking": {"thinking"}, "tool_use": {"id", "name", "input"}}

STOPS = {
    "end_turn": Stop.END,
    "stop_sequence": Stop.END,
    "max_tokens": Stop.LENGTH,
    "model_context_window_exceeded": Stop.LENGTH,
    "tool_use": Stop.TOOL_CALLS,
    "refusal": Stop.REFUSED,
    "pause_turn": Stop.PAUSED,
    "schema_enforcement_failed": Stop.FAILED,
}


# --- Hacia el proveedor


def build_request(
    call: Call, model: str, *, default_max_tokens: int, system_messages: bool = False
) -> Lossy[Object]:
    """``system_messages``: si el modelo admite instrucciones a mitad de la conversación."""
    losses = Losses()
    system, messages = _messages(call.messages, system_messages, losses)
    body: Object = {
        "model": model,
        # Obligatorio en este protocolo: si la aplicación no lo pide, lo pone el catálogo.
        "max_tokens": default_max_tokens
        if call.max_output_tokens is None
        else call.max_output_tokens,
        "messages": messages,
    }
    if system:
        body["system"] = system
    if call.tools:
        body["tools"] = [_tool(tool) for tool in call.tools]
        if choice := _tool_choice(call):
            body["tool_choice"] = choice
    if call.stop:
        body["stop_sequences"] = list(call.stop)
    if call.stream:
        body["stream"] = True
    _reasoning(call, body, losses)
    if call.response_format:
        _format(call.response_format, body, losses)
    for name, value in (
        ("temperature", call.temperature),
        ("top_p", call.top_p),
        ("seed", call.seed),
    ):
        if value is not None:
            losses.add(name, Effect.STYLE)
    return Lossy(body, tuple(losses))


def _messages(
    messages: tuple[Message, ...], system_messages: bool, losses: Losses
) -> tuple[list[Json], list[Json]]:
    system: list[Json] = []
    built: list[Json] = []
    role = ""
    current: list[Json] = []
    for message in messages:
        content = [part for block in message.content if (part := _block(block, losses))]
        if message.role == "system" and (not built or not system_messages):
            if built:
                losses.add("posición de las instrucciones", Effect.CONTRACT)
            system += content
            continue
        # Los resultados van en el mismo mensaje «user» que lo que siga: han de estar todos juntos.
        wanted = "user" if message.role == "tool" else message.role
        if wanted != role:
            role, current = wanted, []
            built.append({"role": role, "content": current})
        current += content
    return system, [entry for entry in built if as_object(entry, "messages")["content"]]


def _block(block: Block, losses: Losses) -> Object | None:
    match block:
        case Text(text, extensions):
            # Un texto vacío es un 400 y no dice nada.
            return {"type": "text", "text": text, **_kept("text", extensions)} if text else None
        case Refusal(text):
            return {"type": "text", "text": text}
        case Image():
            return _image(block)
        case ToolCall(call_id, name, arguments, extensions):
            value = as_object(loads(arguments or "{}", "arguments"), "arguments")
            entry: Object = {"type": "tool_use", "id": safe(call_id), "name": name, "input": value}
            return {**entry, **_kept("tool_use", extensions)}
        case ToolResult(call_id, content, is_error):
            result: Object = {"type": "tool_result", "tool_use_id": safe(call_id)}
            if parts := [part for item in content if (part := _block(item, losses))]:
                result["content"] = list[Json](parts)
            if is_error:
                result["is_error"] = True
            return result
        case Reasoning(text, extensions):
            kept = _kept("thinking", extensions)
            if "signature" in kept:
                return {"type": "thinking", "thinking": text, **kept}
            losses.add("razonamiento de otro origen", Effect.CONTEXT)
        case Opaque(origin, data):
            kind = data.get("type")
            if origin == ORIGIN and isinstance(kind, str) and kind in WHOLE:
                return {"type": kind, **{key: data[key] for key in WHOLE[kind] if key in data}}
            losses.add("bloque de otro origen", Effect.CONTEXT)
    return None


def _kept(kind: str, extensions: Extensions) -> Object:
    own = extensions.get(ORIGIN, {})
    return {key: own[key] for key in KEPT[kind] if key in own}


def _image(image: Image) -> Object:
    source: Object = (
        {"type": "url", "url": image.url}
        if image.url is not None
        else {"type": "base64", "media_type": image.media_type, "data": image.data}
    )
    return {"type": "image", "source": source}


def _tool(tool: Tool) -> Object:
    built: Object = {
        "name": tool.name,
        "input_schema": tool.parameters or {"type": "object", "properties": {}},
    }
    if tool.description is not None:
        built["description"] = tool.description
    if tool.strict is not None:
        built["strict"] = tool.strict
    return built


def _tool_choice(call: Call) -> Object | None:
    choice = call.tool_choice
    if choice is None and call.parallel_tool_calls is not False:
        return None
    mode = choice.mode if choice else "auto"
    built: Object = {"type": "any" if mode == "required" else mode}
    if choice and choice.name is not None:
        built["name"] = choice.name
    if call.parallel_tool_calls is False and mode != "none":
        built["disable_parallel_tool_use"] = True
    return built


def _reasoning(call: Call, body: Object, losses: Losses) -> None:
    if call.effort == "none":
        body["thinking"] = {"type": "disabled"}
        return
    if call.effort is not None:
        if call.effort == "minimal":
            losses.add("effort", Effect.STYLE)
        body["output_config"] = {"effort": "low" if call.effort == "minimal" else call.effort}
    if call.effort is not None or call.show_reasoning:
        display = "summarized" if call.show_reasoning else "omitted"
        body["thinking"] = {"type": "adaptive", "display": display}


def _format(wanted: JsonFormat, body: Object, losses: Losses) -> None:
    if wanted.schema is None:
        losses.add("json_object", Effect.CONTRACT)
        return
    if wanted.description is not None:
        losses.add("response_format.description", Effect.CONTEXT)
    config = as_object(body.get("output_config", {}), "output_config")
    body["output_config"] = {
        **config,
        "format": {"type": "json_schema", "schema": wanted.schema},
    }


# --- Desde el proveedor


def _read_block(entry: Object, losses: Losses) -> Block | None:
    kind = as_text(entry.get("type"), "content.type")
    if kind in WHOLE:
        return Opaque(ORIGIN, entry)
    if kind not in KEPT:
        losses.add(f"bloque {label(kind)}", Effect.CONTEXT)
        return None
    kept: Object = {key: entry[key] for key in KEPT[kind] if entry.get(key)}
    known = {"type", *BLOCK_FIELDS[kind], *KEPT[kind]}
    for key, value in entry.items():
        if value is not None and key not in known:
            losses.add(f"{kind}.{label(key)}", Effect.CONTEXT)
    extensions = {ORIGIN: kept} if kept else {}
    if kind == "text":
        return Text(as_text(entry.get("text"), "content.text"), extensions)
    if kind == "thinking":
        return Reasoning(as_text(entry.get("thinking"), "content.thinking"), extensions)
    return ToolCall(
        as_text(entry.get("id"), "content.id"),
        as_text(entry.get("name"), "content.name"),
        dumps(as_object(entry.get("input"), "content.input")),
        extensions,
    )


def _stop(raw: str | None) -> Stop:
    return STOPS.get(raw or "", Stop.OTHER)


def _usage(raw: Object) -> Usage:
    fresh = as_count(raw.get("input_tokens"), "usage.input_tokens")
    read = as_count(raw.get("cache_read_input_tokens"), "usage.cache_read_input_tokens")
    write = as_count(raw.get("cache_creation_input_tokens"), "usage.cache_creation_input_tokens")
    details = as_object(raw.get("output_tokens_details") or {}, "usage.output_tokens_details")
    return Usage(
        # Aquí «input_tokens» no incluye la caché; en los otros protocolos, sí.
        input=None if fresh is None else fresh + (read or 0) + (write or 0),
        cache_read=read,
        cache_write=write,
        output=as_count(raw.get("output_tokens"), "usage.output_tokens"),
        reasoning=as_count(details.get("thinking_tokens"), "usage.thinking_tokens"),
    )


def parse_response(body: Object) -> Response:
    losses = Losses()
    entries = (as_object(entry, "content") for entry in as_list(body.get("content"), "content"))
    content = tuple(block for entry in entries if (block := _read_block(entry, losses)))
    raw = as_optional_text(body.get("stop_reason"), "stop_reason")
    return Response(
        as_text(body.get("id"), "id"),
        as_text(body.get("model"), "model"),
        content,
        finished(_stop(raw), content),
        raw,
        _usage(as_object(body.get("usage") or {}, "usage")),
        tuple(losses),
    )


class StreamDecoder:
    def __init__(self) -> None:
        self._usage: Object = {}
        self._raw_stop: str | None = None
        self._losses = Losses()
        # Por índice del proveedor: bloque abierto y lo que se le añade al cerrarlo.
        self._open: dict[int, tuple[Block, Object]] = {}
        self._whole_input: dict[int, str] = {}
        self._done = False

    def feed(self, data: Object) -> list[Event]:
        match data.get("type"):
            case "message_start":
                message = as_object(data.get("message"), "message")
                self._count(message.get("usage"))
                name = as_text(message.get("model"), "message.model")
                return [Started(as_text(message.get("id"), "message.id"), name)]
            case "content_block_start":
                return self._start(data)
            case "content_block_delta":
                return self._delta(data)
            case "content_block_stop":
                return self._end(as_count(data.get("index"), "index") or 0)
            case "message_delta":
                delta = as_object(data.get("delta"), "delta")
                self._raw_stop = as_optional_text(delta.get("stop_reason"), "delta.stop_reason")
                self._count(data.get("usage"))
            case "message_stop":
                self._done = True
                usage = _usage(self._usage)
                stop = _stop(self._raw_stop)
                return [Finished(stop, self._raw_stop, usage, tuple(self._losses))]
            case "error":
                failure = as_object(data.get("error"), "error")
                raise UpstreamError(failure.get("type"))
            case "ping":
                return [Heartbeat()]
        # Un tipo nuevo no es un error: la política de versiones avisa de que llegarán.
        return []

    def close(self) -> list[Event]:
        if not self._done:
            raise Interrupted
        return []

    def _count(self, usage: Json) -> None:
        """Las cuentas son acumuladas: la última manda, salvo si llega nula."""
        news = as_object(usage or {}, "usage").items()
        self._usage |= {key: value for key, value in news if value is not None}

    def _start(self, data: Object) -> list[Event]:
        index = as_count(data.get("index"), "index") or 0
        block = _read_block(as_object(data.get("content_block"), "content_block"), self._losses)
        if block is None:
            return []
        if isinstance(block, ToolCall):
            # «input» llega vacío y crece como texto. Si llegara entero, no habría partes.
            self._whole_input[index] = block.arguments
            block = ToolCall(block.id, block.name, "", block.extensions)
        self._open[index] = (block, {})
        return [BlockStart(index, block)]

    def _delta(self, data: Object) -> list[Event]:
        index = as_count(data.get("index"), "index") or 0
        if index not in self._open:
            return [Heartbeat()]
        delta = as_object(data.get("delta"), "delta")
        extra = self._open[index][1]
        text = ""
        match delta.get("type"):
            case "text_delta":
                text = as_text(delta.get("text"), "delta.text")
            case "thinking_delta":
                text = as_text(delta.get("thinking"), "delta.thinking")
            case "input_json_delta":
                text = as_text(delta.get("partial_json"), "delta.partial_json")
                if text:
                    self._whole_input.pop(index, None)
            case "signature_delta":
                extra["signature"] = as_text(delta.get("signature"), "delta.signature")
            case "citations_delta":
                cited = as_list(extra.get("citations"), "citations")
                extra["citations"] = [*cited, delta.get("citation")]
            case _:
                self._losses.add("parte desconocida de un bloque", Effect.CONTEXT)
        # Los vacíos mantienen viva la conexión mientras el modelo razona.
        return [BlockDelta(index, text) if text else Heartbeat()]

    def _end(self, index: int) -> list[Event]:
        if index not in self._open:
            return []
        _, extra = self._open.pop(index)
        whole = self._whole_input.pop(index, "")
        events: list[Event] = [BlockDelta(index, whole)] if whole else []
        return [*events, BlockEnd(index, {ORIGIN: extra} if extra else {})]
