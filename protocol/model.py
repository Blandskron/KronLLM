"""El modelo canónico: lo que KronLLM entiende de una conversación, venga del protocolo que venga.

Un mensaje es una lista de bloques. Lo que solo entiende un proveedor viaja en ``extensions``, sin
interpretar, bajo el nombre de su **origen**, y solo vuelve a ese origen. Lo que no se puede
expresar no desaparece: queda como ``Loss``.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from protocol.reading import Object

type Extensions = Mapping[str, Object]


@dataclass(frozen=True, slots=True)
class Text:
    text: str
    extensions: Extensions = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Image:
    """Por dirección (``url``) o incluida en base64 (``media_type``, ``data``). No se descarga."""

    url: str | None = None
    media_type: str | None = None
    data: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class ToolCall:
    """``arguments`` es el JSON como lo escribió el modelo: puede estar cortado o ser inválido."""

    id: str
    name: str
    arguments: str
    extensions: Extensions = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolResult:
    call_id: str
    content: tuple[Text | Image, ...]
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class Reasoning:
    """``text`` puede estar vacío: lo que importa al proveedor es su firma, en ``extensions``."""

    text: str
    extensions: Extensions = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Refusal:
    text: str


@dataclass(frozen=True, slots=True)
class Opaque:
    """Un bloque que solo entiende su origen y hay que devolverle entero."""

    origin: str
    data: Object


type Block = Text | Image | ToolCall | ToolResult | Reasoning | Refusal | Opaque
type Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: tuple[Block, ...]


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str | None = None
    parameters: Object | None = None
    strict: bool | None = None


@dataclass(frozen=True, slots=True)
class ToolChoice:
    mode: Literal["auto", "none", "required", "tool"]
    name: str | None = None


@dataclass(frozen=True, slots=True)
class JsonFormat:
    """La respuesta, en JSON. Sin ``schema`` vale cualquier objeto."""

    schema: Object | None = None
    name: str = ""
    description: str | None = None
    strict: bool | None = None


type Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True, slots=True)
class Call:
    """Una petición. ``None`` es «no lo pidió», distinto de cualquier valor."""

    messages: tuple[Message, ...]
    tools: tuple[Tool, ...] = ()
    tool_choice: ToolChoice | None = None
    parallel_tool_calls: bool | None = None
    max_output_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    stop: tuple[str, ...] = ()
    seed: int | None = None
    effort: Effort | None = None
    response_format: JsonFormat | None = None
    show_reasoning: bool = False
    stream: bool = False


class Stop(StrEnum):
    END = "end"
    LENGTH = "length"
    TOOL_CALLS = "tool_calls"
    REFUSED = "refused"
    PAUSED = "paused"  # el proveedor espera que se le devuelva el turno para seguir
    FAILED = "failed"  # la salida no sirve, aunque llegara con un 200
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens informados. ``None`` es desconocido, **no cero**.

    Los totales incluyen sus partes: ``input`` cuenta lo leído y escrito en caché, y ``output``, el
    razonamiento. Cada proveedor suma de una forma; aquí ya está igualado.
    """

    input: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    output: int | None = None
    reasoning: int | None = None


class Effect(StrEnum):
    """Qué le pasa a la petición por no poder expresar algo (ADR-08)."""

    CONTRACT = "contract"  # la aplicación pidió algo que no se cumplirá: rechazar o elegir otro
    CONTEXT = "context"  # el modelo verá menos que antes; la respuesta sigue siendo válida
    STYLE = "style"  # un ajuste se omite o se aproxima


@dataclass(frozen=True, slots=True)
class Loss:
    """Algo que no se pudo expresar. Dice qué, nunca su contenido."""

    what: str
    effect: Effect


class Losses:
    """Pérdidas sin repetir y en orden."""

    def __init__(self) -> None:
        self._found: dict[Loss, None] = {}

    def add(self, what: str, effect: Effect) -> None:
        self._found[Loss(what, effect)] = None

    def __iter__(self) -> Iterator[Loss]:
        return iter(self._found)


@dataclass(frozen=True, slots=True)
class Lossy[T]:
    value: T
    losses: tuple[Loss, ...] = ()


@dataclass(frozen=True, slots=True)
class Response:
    id: str
    model: str
    content: tuple[Block, ...]
    stop: Stop
    raw_stop: str | None = None
    usage: Usage = field(default_factory=Usage)
    losses: tuple[Loss, ...] = ()


def finished(stop: Stop, content: tuple[Block, ...]) -> Stop:
    """Gemini y algún compatible dicen «fin normal» aunque pidan una herramienta."""
    calls = any(isinstance(block, ToolCall) for block in content)
    return Stop.TOOL_CALLS if stop is Stop.END and calls else stop
