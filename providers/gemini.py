"""Google Gemini, ``generateContent`` y ``streamGenerateContent`` (v1beta).

Google lo llama «legacy» y recomienda su Interactions API; la elección está en ADR-06.
Fuentes, consultadas el 2026-12-23: el esquema
https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta (revisión 20261222) y
https://ai.google.dev/gemini-api/docs/thought-signatures?generate-content=true. Para el formato, el
2026-12-28, https://ai.google.dev/gemini-api/docs/structured-output: ignora partes del esquema.
"""

import re
from collections.abc import Mapping
from dataclasses import replace

from core.net import Request
from core.secret import Secret
from protocol.embeddings import Embed, Embeddings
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
    collect,
)
from protocol.failure import Kind, UpstreamFailure
from protocol.model import (
    Block,
    Call,
    Effect,
    Extensions,
    Image,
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
    dumps,
    label,
    loads,
    wire,
)
from providers import embeddings
from providers.adapter import Target
from providers.compatible import SECONDS
from providers.ids import PREFIX, invented

ORIGIN = "gemini"
SIGNATURE = "thoughtSignature"
# Valor que Google documenta para historiales de otro modelo. Sin él, responde 400.
FOREIGN_SIGNATURE = "skip_thought_signature_validator"

LEVELS = {
    "none": "MINIMAL",
    "minimal": "MINIMAL",
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
    "xhigh": "XHIGH",
    "max": "XHIGH",
}
STOPS = {
    "STOP": Stop.END,
    "MAX_TOKENS": Stop.LENGTH,
    "SAFETY": Stop.REFUSED,
    "RECITATION": Stop.REFUSED,
    "BLOCKLIST": Stop.REFUSED,
    "PROHIBITED_CONTENT": Stop.REFUSED,
    "SPII": Stop.REFUSED,
    "IMAGE_SAFETY": Stop.REFUSED,
    "IMAGE_PROHIBITED_CONTENT": Stop.REFUSED,
    "IMAGE_RECITATION": Stop.REFUSED,
    "MALFORMED_FUNCTION_CALL": Stop.FAILED,
    "MALFORMED_RESPONSE": Stop.FAILED,
    "MISSING_THOUGHT_SIGNATURE": Stop.FAILED,
    "UNEXPECTED_TOOL_CALL": Stop.FAILED,
    "TOO_MANY_TOOL_CALLS": Stop.FAILED,
    "CONTINUATION": Stop.PAUSED,
}


# --- Hacia el proveedor


def build_request(call: Call) -> Lossy[Object]:
    """El modelo y el streaming van en la dirección, no en el cuerpo."""
    losses = Losses()
    system, contents = _contents(call.messages, losses)
    body: Object = {"contents": contents}
    if system:
        body["systemInstruction"] = {"parts": system}
    if call.tools:
        body["tools"] = [{"functionDeclarations": [_tool(tool, losses) for tool in call.tools]}]
        if choice := call.tool_choice:
            modes = {"auto": "AUTO", "none": "NONE", "required": "ANY", "tool": "ANY"}
            config: Object = {"mode": modes[choice.mode]}
            if choice.name is not None:
                config["allowedFunctionNames"] = [choice.name]
            body["toolConfig"] = {"functionCallingConfig": config}
        if call.parallel_tool_calls is False:
            losses.add("parallel_tool_calls", Effect.CONTRACT)
    if generation := _generation(call, losses):
        body["generationConfig"] = generation
    return Lossy(body, tuple(losses))


def _generation(call: Call, losses: Losses) -> Object:
    thinking: Object = {}
    if call.effort is not None:
        if call.effort in {"none", "max"}:
            losses.add("effort", Effect.STYLE)
        thinking["thinkingLevel"] = LEVELS[call.effort]
    if call.show_reasoning:
        thinking["includeThoughts"] = True
    wanted = call.response_format
    if wanted and wanted.strict:
        losses.add("strict", Effect.CONTRACT)
    if wanted and wanted.description is not None:
        losses.add("response_format.description", Effect.CONTEXT)
    options: Object = {
        "maxOutputTokens": call.max_output_tokens,
        "temperature": call.temperature,
        "topP": call.top_p,
        "stopSequences": list(call.stop) or None,
        "seed": call.seed,
        "thinkingConfig": thinking or None,
        "responseMimeType": "application/json" if wanted else None,
        # ``responseFormat`` es más nuevo, pero su esquema y su SDK no coinciden en la forma.
        "responseJsonSchema": wanted.schema if wanted else None,
    }
    return {name: value for name, value in options.items() if value is not None}


def _tool(tool: Tool, losses: Losses) -> Object:
    if tool.strict:
        losses.add("strict", Effect.CONTRACT)
    # «description» es obligatoria aquí y optativa en los demás.
    built: Object = {"name": tool.name, "description": tool.description or tool.name}
    if tool.parameters is not None:
        built["parametersJsonSchema"] = tool.parameters
    return built


def _contents(messages: tuple[Message, ...], losses: Losses) -> tuple[list[Json], list[Json]]:
    names = {
        block.id: block.name
        for message in messages
        for block in message.content
        if isinstance(block, ToolCall)
    }
    # Solo se validan las firmas del turno en curso: desde el último mensaje de la persona.
    turn = max((i for i, message in enumerate(messages) if message.role == "user"), default=0)
    system: list[Json] = []
    contents: list[Json] = []
    previous = ""
    for position, message in enumerate(messages):
        parts: list[Json] = []
        for block in message.content:
            if part := _part(block, names, losses):
                parts.append(part)
        if message.role == "system":
            if contents:
                losses.add("posición de las instrucciones", Effect.CONTRACT)
            system += parts
            continue
        if message.role == "assistant" and position > turn:
            _sign(parts, losses)
        if message.role == "tool" and previous == "tool":
            # Los resultados de llamadas en paralelo van juntos; intercalados son un 400.
            as_list(as_object(contents[-1], "contents")["parts"], "parts").extend(parts)
        elif parts:
            role = "model" if message.role == "assistant" else "user"
            contents.append({"role": role, "parts": parts})
        previous = message.role
    return system, contents


def _sign(parts: list[Json], losses: Losses) -> None:
    """Marca como ajena la primera llamada de un mensaje que no trae ninguna firma de Google."""
    entries = [as_object(part, "parts") for part in parts]
    calls = [entry for entry in entries if "functionCall" in entry]
    if calls and not any(SIGNATURE in entry for entry in entries):
        calls[0][SIGNATURE] = FOREIGN_SIGNATURE
        losses.add("razonamiento de otro origen", Effect.CONTEXT)


def _signature(extensions: Extensions) -> Object:
    own = extensions.get(ORIGIN, {})
    return {SIGNATURE: own[SIGNATURE]} if SIGNATURE in own else {}


def _part(block: Block, names: dict[str, str], losses: Losses) -> Object | None:
    match block:
        case Text(text, extensions):
            signature = _signature(extensions)
            # Al final de un stream la firma puede llegar en un texto vacío: hay que devolverlo.
            return {"text": text, **signature} if text or signature else None
        case Refusal(text):
            return {"text": text}
        case Image():
            return _image(block, losses)
        case ToolCall(call_id, name, arguments, extensions):
            value = as_object(loads(arguments or "{}", "arguments"), "arguments")
            call: Object = {**_known(call_id), "name": name, "args": value}
            return {"functionCall": call, **_signature(extensions)}
        case ToolResult(call_id):
            if call_id not in names:
                raise Malformed("tool_call_id", "el identificador de una llamada anterior")
            return {"functionResponse": _result(block, names[call_id], losses)}
        case Reasoning(text, extensions) if ORIGIN in extensions:
            return {"text": text, "thought": True, **_signature(extensions)}
        case Reasoning():
            losses.add("razonamiento de otro origen", Effect.CONTEXT)
        case Opaque():
            losses.add("bloque de otro origen", Effect.CONTEXT)
    return None


def _known(call_id: str) -> Object:
    """Un identificador inventado aquí no se envía: Gemini no lo dio."""
    return {} if call_id.startswith(PREFIX) else {"id": call_id}


def _result(result: ToolResult, name: str, losses: Losses) -> Object:
    text = "".join(item.text for item in result.content if isinstance(item, Text))
    built: Object = {
        **_known(result.call_id),
        "name": name,
        "response": {"error" if result.is_error else "output": text},
    }
    images = [item for item in result.content if isinstance(item, Image)]
    if parts := [part for item in images if (part := _image(item, losses))]:
        built["parts"] = list[Json](parts)
    return built


def _image(image: Image, losses: Losses) -> Object | None:
    if image.detail not in {None, "auto"}:
        losses.add("detail", Effect.STYLE)
    if image.url is not None:
        # «fileUri» solo está documentado para archivos subidos a Google, y KronLLM no descarga.
        losses.add("imagen por dirección", Effect.CONTRACT)
        return None
    return {"inlineData": {"mimeType": image.media_type, "data": image.data}}


# --- Desde el proveedor


def _read_part(part: Object, call_id: str, losses: Losses) -> Block | None:
    kept: Object = {SIGNATURE: part[SIGNATURE]} if part.get(SIGNATURE) else {}
    extensions = {ORIGIN: kept} if kept else {}
    if "functionCall" in part:
        call = as_object(part["functionCall"], "functionCall")
        return ToolCall(
            as_optional_text(call.get("id"), "functionCall.id") or call_id,
            as_text(call.get("name"), "functionCall.name"),
            dumps(as_object(call.get("args") or {}, "functionCall.args")),
            extensions,
        )
    if "text" in part:
        text = as_text(part["text"], "text")
        return Reasoning(text, {ORIGIN: kept}) if part.get("thought") else Text(text, extensions)
    if "inlineData" in part:
        blob = as_object(part["inlineData"], "inlineData")
        if kept:
            losses.add("firma de una imagen", Effect.CONTEXT)
        media_type = as_text(blob.get("mimeType"), "inlineData.mimeType")
        return Image(media_type=media_type, data=as_text(blob.get("data"), "inlineData.data"))
    for name in sorted(part.keys() - {SIGNATURE, "thought"}):
        losses.add(f"parte {label(name)}", Effect.CONTEXT)
    return None


def _usage(raw: Json) -> Usage:
    usage = as_object(raw or {}, "usageMetadata")

    def count(name: str) -> int | None:
        return as_count(usage.get(name), f"usageMetadata.{name}")

    prompt, tools = count("promptTokenCount"), count("toolUsePromptTokenCount")
    visible, thoughts = count("candidatesTokenCount"), count("thoughtsTokenCount")
    # Aquí el razonamiento se cuenta aparte de la salida; en los otros protocolos, dentro.
    output = None if visible is None and thoughts is None else (visible or 0) + (thoughts or 0)
    return Usage(
        input=None if prompt is None else prompt + (tools or 0),
        cache_read=count("cachedContentTokenCount"),
        output=output,
        reasoning=thoughts,
    )


class StreamDecoder:
    """Cada evento es una respuesta entera con algunas partes más.

    Una respuesta sin streaming es un stream de un solo evento: se lee con el mismo código.
    """

    def __init__(self) -> None:
        self._losses = Losses()
        self._started: Started | None = None
        self._raw_stop: str | None = None
        self._blocked = False
        self._usage = Usage()
        self._count = 0
        self._open: Text | Reasoning | None = None

    def feed(self, data: Object) -> list[Event]:
        if failure := data.get("error"):
            status = as_object(failure, "error").get("status")
            raise UpstreamError(status)
        events: list[Event] = []
        if self._started is None:
            identifier = as_optional_text(data.get("responseId"), "responseId") or ""
            name = as_optional_text(data.get("modelVersion"), "modelVersion") or ""
            self._started = Started(identifier, name)
            events.append(self._started)
        if data.get("usageMetadata"):
            self._usage = _usage(data["usageMetadata"])
        feedback = as_object(data.get("promptFeedback") or {}, "promptFeedback")
        if reason := as_optional_text(feedback.get("blockReason"), "blockReason"):
            self._raw_stop, self._blocked = reason, True
        if candidates := as_list(data.get("candidates"), "candidates"):
            events += self._candidate(as_object(candidates[0], "candidates"))
        return events or [Heartbeat()]

    def close(self) -> list[Event]:
        if self._raw_stop is None:
            raise Interrupted
        stop = Stop.REFUSED if self._blocked else STOPS.get(self._raw_stop, Stop.OTHER)
        end = Finished(stop, self._raw_stop, self._usage, tuple(self._losses))
        return [*self._end(), end]

    def _candidate(self, candidate: Object) -> list[Event]:
        for name in ("citationMetadata", "groundingMetadata", "continuationToken"):
            if candidate.get(name):
                self._losses.add(name, Effect.CONTEXT)
        raw = as_optional_text(candidate.get("finishReason"), "finishReason")
        self._raw_stop = raw or self._raw_stop
        events: list[Event] = []
        content = as_object(candidate.get("content") or {}, "content")
        for entry in as_list(content.get("parts"), "parts"):
            events += self._part(as_object(entry, "parts"))
        return events

    def _part(self, part: Object) -> list[Event]:
        identifier = self._started.id if self._started else ""
        block = _read_part(part, invented(identifier, self._count), self._losses)
        if block is None:
            return []
        if isinstance(block, Text | Reasoning):
            return self._text(block)
        ended = self._end()
        index = self._next()
        if isinstance(block, ToolCall):
            grows: Event = BlockDelta(index, block.arguments)
            start = BlockStart(index, ToolCall(block.id, block.name, ""))
            return [*ended, start, grows, BlockEnd(index, block.extensions)]
        return [*ended, BlockStart(index, block), BlockEnd(index)]

    def _text(self, block: Text | Reasoning) -> list[Event]:
        # Una parte firmada se devuelve tal cual llegó: no se junta con las de alrededor.
        signed = SIGNATURE in block.extensions.get(ORIGIN, {})
        events: list[Event] = []
        if signed or type(self._open) is not type(block):
            events = [*self._end(), BlockStart(self._next(), type(block)(""))]
            self._open = block
        if block.text:
            events.append(BlockDelta(self._count - 1, block.text))
        return events + (self._end() if signed else [])

    def _next(self) -> int:
        self._count += 1
        return self._count - 1

    def _end(self) -> list[Event]:
        if self._open is None:
            return []
        extensions, self._open = self._open.extensions, None
        return [BlockEnd(self._count - 1, extensions)]


def parse_response(body: Object) -> Response:
    decoder = StreamDecoder()
    return collect([*decoder.feed(body), *decoder.close()])


# --- Adaptador HTTP. El núcleo sigue siendo el único que envía.
# Esquema oficial v1beta, revisión 20261229, consultado el 2027-01-02:
# https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta
# https://ai.google.dev/api/generate-content, https://ai.google.dev/api/embeddings,
# https://ai.google.dev/api/models, https://ai.google.dev/gemini-api/docs/troubleshooting.

API_KEY_HEADER = "x-goog-api-key"
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
# Estas familias ignoran silenciosamente temperature/topP en la API actual (2027-01-02).
IGNORES_SAMPLING = re.compile(r"gemini-(?:3\.[5-8]-flash(?:-|$)|4(?:[.-]|$))")
KINDS = {
    401: Kind.CREDENTIAL,
    403: Kind.CREDENTIAL,
    402: Kind.QUOTA,
    404: Kind.NOT_FOUND,
    429: Kind.RATE_LIMITED,
    503: Kind.OVERLOADED,
    408: Kind.UNCERTAIN,
    499: Kind.UNCERTAIN,
    504: Kind.UNCERTAIN,
}
# No exponemos códigos arbitrarios procedentes de la cuenta.
CODES = frozenset(
    {
        "INVALID_ARGUMENT",
        "FAILED_PRECONDITION",
        "UNAUTHENTICATED",
        "PERMISSION_DENIED",
        "NOT_FOUND",
        "RESOURCE_EXHAUSTED",
        "INTERNAL",
        "UNAVAILABLE",
        "DEADLINE_EXCEEDED",
        "CANCELLED",
        "ABORTED",
        "API_KEY_INVALID",
        "API_KEY_EXPIRED",
    }
)


def model_id(name: str) -> str | None:
    value = name.removeprefix("models/")
    return value if MODEL_ID.fullmatch(value) else None


def headers(credential: Secret[str] | None) -> dict[str, str | Secret[str]]:
    return {API_KEY_HEADER: credential} if credential is not None else {}


def read_models(body: bytes) -> frozenset[str] | None:
    try:
        answer = as_object(loads(body, "models"), "models")
        # Una lista incompleta no permite afirmar que un modelo no existe.
        if "models" not in answer or answer.get("nextPageToken"):
            return None
        items = as_list(answer["models"], "models")
        found: set[str] = set()
        for item in items:
            name = as_text(as_object(item, "models").get("name"), "name")
            if name.startswith("models/") and (identifier := model_id(name)):
                found.add(identifier)
        return frozenset(found)
    except Malformed:
        return None


def _request(target: Target, operation: str, body: Lossy[Object]) -> Lossy[Request]:
    # Nunca se interpreta el nombre como fragmento, parámetros o ruta elegida por el cliente.
    identifier = model_id(target.model)
    losses = Losses()
    for loss in body.losses:
        losses.add(loss.what, loss.effect)
    if identifier is None:
        losses.add("model", Effect.CONTRACT)
    sent = {**headers(target.credential), "Content-Type": "application/json"}
    request = Request(
        "POST",
        f"{target.base_url}/models/{identifier or 'invalid'}:{operation}",
        sent,
        wire(body.value),
    )
    return Lossy(request, tuple(losses))


class GenerateContent:
    def chat(self, call: Call, target: Target) -> Lossy[Request]:
        method = "streamGenerateContent?alt=sse" if call.stream else "generateContent"
        identifier = model_id(target.model)
        losses = Losses()
        if identifier and IGNORES_SAMPLING.match(identifier):
            for field in ("temperature", "top_p"):
                if getattr(call, field) is not None:
                    losses.add(field, Effect.STYLE)
            call = replace(call, temperature=None, top_p=None)
        body = build_request(call)
        for loss in body.losses:
            losses.add(loss.what, loss.effect)
        return _request(target, method, Lossy(body.value, tuple(losses)))

    def read_chat(self, body: Object) -> Response:
        return parse_response(body)

    def decoder(self) -> StreamDecoder:
        return StreamDecoder()

    def embeddings(self, embed: Embed, target: Target) -> Lossy[Request]:
        model = f"models/{model_id(target.model) or 'invalid'}"
        config: Object = {"autoTruncate": False}
        if embed.dimensions is not None:
            config["outputDimensionality"] = embed.dimensions
        requests: list[Json] = [
            {"model": model, "content": {"parts": [{"text": text}]}, "embedContentConfig": config}
            for text in embed.texts
        ]
        return _request(target, "batchEmbedContents", Lossy({"requests": requests}))

    def read_embeddings(self, body: Object, embed: Embed) -> Embeddings:
        # La API no devuelve el nombre del modelo: no lo inventamos. El gateway devuelve el alias.
        data: list[Json] = [
            {"embedding": as_object(item, "embeddings").get("values")}
            for item in as_list(body.get("embeddings"), "embeddings")
        ]
        usage = as_object(body.get("usageMetadata") or {}, "usageMetadata")
        return embeddings.parse_response(
            {"data": data, "model": "", "usage": {"prompt_tokens": usage.get("promptTokenCount")}},
            embed,
        )

    def classify(self, status: int, headers: Mapping[str, str], body: bytes) -> UpstreamFailure:
        try:
            error = as_object(as_object(loads(body, "error"), "error").get("error"), "error")
        except Malformed:
            error = {}
        raw = error.get("status")
        code = raw if isinstance(raw, str) and raw in CODES else None
        kind = KINDS.get(status, Kind.SERVER if status >= 500 else Kind.REJECTED)
        if status < 400:
            kind = Kind.UNCERTAIN
        # La clave inválida puede llegar como 400; solo el motivo estructurado conocido.
        details = error.get("details")
        for item in details if isinstance(details, list) else ():
            if isinstance(item, dict) and item.get("reason") in (
                "API_KEY_INVALID",
                "API_KEY_EXPIRED",
            ):
                kind, code = Kind.CREDENTIAL, str(item["reason"])
        message = error.get("message")
        if (
            kind is Kind.REJECTED
            and isinstance(message, str)
            and any(
                field in message
                for field in ("responseSchema", "responseJsonSchema", "responseMimeType")
            )
        ):
            kind = Kind.FORMAT
        after = headers.get("retry-after", "")
        return UpstreamFailure(
            kind,
            status=status,
            code=code,
            retry_after=float(after) if SECONDS.fullmatch(after) else None,
        )
