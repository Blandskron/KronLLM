"""Una respuesta por partes. Todo bloque se abre, crece y se cierra; varios pueden convivir."""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from protocol.model import (
    Block,
    Extensions,
    Loss,
    Reasoning,
    Refusal,
    Response,
    Stop,
    Text,
    ToolCall,
    Usage,
    finished,
)
from protocol.reading import Json, ProtocolError, label


class Interrupted(ProtocolError):
    """El stream terminó sin decir que terminaba. Lo recibido está incompleto."""

    def __init__(self) -> None:
        super().__init__("el proveedor cortó la respuesta antes de terminarla")


class UpstreamError(ProtocolError):
    """El proveedor avisó de un error dentro de un stream que empezó bien.

    ``kind`` es su código. Su mensaje no se guarda: puede llevar datos de la cuenta.
    """

    def __init__(self, kind: Json) -> None:
        super().__init__("el proveedor informó de un error durante la respuesta")
        self.kind = label(kind)


@dataclass(frozen=True, slots=True)
class Started:
    id: str
    model: str


@dataclass(frozen=True, slots=True)
class BlockStart:
    """``block`` llega vacío y crece con ``BlockDelta``, o entero si no puede crecer."""

    index: int
    block: Block


@dataclass(frozen=True, slots=True)
class BlockDelta:
    index: int
    text: str


@dataclass(frozen=True, slots=True)
class BlockEnd:
    index: int
    extensions: Extensions = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Heartbeat:
    """El proveedor sigue vivo sin nada que enseñar. Quien espera debe saberlo."""


@dataclass(frozen=True, slots=True)
class Finished:
    stop: Stop
    raw_stop: str | None = None
    usage: Usage = field(default_factory=Usage)
    losses: tuple[Loss, ...] = ()


type Event = Started | BlockStart | BlockDelta | BlockEnd | Heartbeat | Finished


def grown(block: Block, text: str, extensions: Extensions) -> Block:
    match block:
        case Text() | Reasoning():
            merged = {**block.extensions, **extensions}
            return replace(block, text=block.text + text, extensions=merged)
        case Refusal():
            return replace(block, text=block.text + text)
        case ToolCall():
            merged = {**block.extensions, **extensions}
            return replace(block, arguments=block.arguments + text, extensions=merged)
        case _:
            return block


class Collector:
    """Reconstruye la respuesta completa a partir de sus partes."""

    def __init__(self) -> None:
        self._started = Started("", "")
        self._finished: Finished | None = None
        self._open: dict[int, tuple[Block, list[str]]] = {}
        self._closed: dict[int, Block] = {}

    def add(self, event: Event) -> None:
        match event:
            case Started():
                self._started = event
            case BlockStart(index, block):
                self._open[index] = (block, [])
            case BlockDelta(index, text):
                self._open[index][1].append(text)
            case BlockEnd(index, extensions):
                block, texts = self._open.pop(index)
                self._closed[index] = grown(block, "".join(texts), extensions)
            case Finished():
                self._finished = event
            case Heartbeat():
                pass

    @property
    def content(self) -> tuple[Block, ...]:
        """Los bloques ya cerrados, en el orden en que se abrieron."""
        return tuple(self._closed[index] for index in sorted(self._closed))

    def response(self) -> Response:
        if self._finished is None or self._open:
            raise Interrupted
        end = self._finished
        return Response(
            self._started.id,
            self._started.model,
            self.content,
            finished(end.stop, self.content),
            end.raw_stop,
            end.usage,
            end.losses,
        )


def collect(events: Iterable[Event]) -> Response:
    collector = Collector()
    for event in events:
        collector.add(event)
    return collector.response()
