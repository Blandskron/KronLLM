"""Lo que Chat Completions no sabe decir, en un campo aparte del mensaje: ``kronllm``.

La aplicación lo devuelve sin mirarlo al continuar la conversación. Quien no lo devuelva sigue
funcionando, sin el razonamiento anterior.

Viene del cliente, así que **no es de fiar**: cada adaptador solo toma de él las claves que conoce.
La huella no es una defensa; evita pegar una firma a un texto que la aplicación ha editado.
"""

import hashlib

from protocol.model import Block, Extensions, Opaque, Reasoning, Text, ToolCall
from protocol.reading import (
    Json,
    Malformed,
    Object,
    as_count,
    as_list,
    as_object,
    as_text,
    wire,
)

FIELD = "kronllm"
VERSION = 1


def _digest(text: str, calls: list[ToolCall]) -> str:
    visible: list[Json] = [text]
    for call in calls:
        visible += [call.id, call.name, call.arguments]
    return hashlib.sha256(wire(visible)).hexdigest()


def _text(blocks: tuple[Block, ...]) -> str:
    return "".join(block.text for block in blocks if isinstance(block, Text))


def pack(blocks: tuple[Block, ...]) -> Object | None:
    """Solo lo que el mensaje no enseña ya. ``None`` si no falta nada."""
    entries: list[Json] = []
    hidden = False
    for block in blocks:
        match block:
            case Text(text, extensions):
                entry: Object = {"type": "text", "length": len(text)}
            case ToolCall(extensions=extensions):
                entry = {"type": "tool_call"}
            case Reasoning(text, extensions):
                entry, hidden = {"type": "reasoning", "text": text}, True
            case Opaque(origin, data):
                entry, hidden = {"type": "opaque", "origin": origin, "data": data}, True
                extensions = {}
            case _:
                continue
        if extensions:
            entry["extensions"], hidden = dict(extensions), True
        entries.append(entry)
    if not hidden:
        return None
    calls = [block for block in blocks if isinstance(block, ToolCall)]
    return {"version": VERSION, "digest": _digest(_text(blocks), calls), "blocks": entries}


def unpack(value: Json, text: str, calls: list[ToolCall]) -> tuple[Block, ...] | None:
    """Los bloques originales, o ``None`` si el campo no corresponde al mensaje."""
    try:
        envelope = as_object(value, FIELD)
        if envelope.get("version") != VERSION or envelope.get("digest") != _digest(text, calls):
            return None
        return _blocks(as_list(envelope.get("blocks"), FIELD), text, calls)
    except Malformed:
        return None


def _blocks(entries: list[Json], text: str, calls: list[ToolCall]) -> tuple[Block, ...] | None:
    blocks: list[Block] = []
    position = used = 0
    for item in entries:
        entry = as_object(item, FIELD)
        extensions = _extensions(entry)
        match entry.get("type"):
            case "text":
                length = as_count(entry.get("length"), FIELD) or 0
                blocks.append(Text(text[position : position + length], extensions))
                position += length
            case "tool_call" if used < len(calls):
                call = calls[used]
                blocks.append(ToolCall(call.id, call.name, call.arguments, extensions))
                used += 1
            case "reasoning":
                blocks.append(Reasoning(as_text(entry.get("text"), FIELD), extensions))
            case "opaque":
                origin = as_text(entry.get("origin"), FIELD)
                blocks.append(Opaque(origin, as_object(entry.get("data"), FIELD)))
            case _:
                return None
    return tuple(blocks) if position == len(text) and used == len(calls) else None


def _extensions(entry: Object) -> Extensions:
    found = as_object(entry.get("extensions") or {}, FIELD)
    return {origin: as_object(data, FIELD) for origin, data in found.items()}
