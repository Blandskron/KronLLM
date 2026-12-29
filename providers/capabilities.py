"""Lo que admite un modelo en un destino, y de dónde sale cada dato (ADR-08).

Lo que nadie ha dicho es desconocido: se envía, y el proveedor decide. Lo que alguien declaró que no
admite no se envía: si cambia el contrato, se rechaza; si es un ajuste de estilo, se omite y se
avisa.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from protocol.model import (
    Call,
    Effect,
    Image,
    Losses,
    Lossy,
    Opaque,
    Reasoning,
    Refusal,
    Text,
    ToolCall,
    ToolResult,
)
from protocol.reading import Object

# Sí o no.
FEATURES = ("tools", "images", "json_schema", "temperature")
# Tokens.
LIMITS = ("context_window", "max_output_tokens")
# Ningún tokenizador conocido junta tantos bytes por token en un texto normal. Dividir por un número
# alto da una cuenta por debajo de la real: solo rechaza lo que con seguridad no cabe.
BYTES_PER_TOKEN = 16


class Source(StrEnum):
    """De dónde sale un dato. Por ahora, solo de quien administra (en ``kronllm.toml``)."""

    DECLARED = "declared"


@dataclass(frozen=True)
class Capabilities:
    declared: Mapping[str, bool | int] = field(default_factory=dict)

    def feature(self, name: str) -> bool | None:
        value = self.declared.get(name)
        return value if isinstance(value, bool) else None

    def limit(self, name: str) -> int | None:
        value = self.declared.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def known(self) -> Object:
        """Para quien pregunta: cada dato con su origen. Lo desconocido no aparece."""
        return {
            name: {"value": self.declared[name], "source": str(Source.DECLARED)}
            for name in (*FEATURES, *LIMITS)
            if name in self.declared
        }


UNKNOWN = Capabilities()


def common(found: Sequence[Capabilities]) -> Capabilities:
    """Lo que vale para todos: un sí o un no si todos lo dicen igual; de un límite, el menor."""
    merged: dict[str, bool | int] = {}
    for name in FEATURES:
        values = {capabilities.feature(name) for capabilities in found}
        if len(values) == 1 and (value := values.pop()) is not None:
            merged[name] = value
    for name in LIMITS:
        limits = [capabilities.limit(name) for capabilities in found]
        if limits and all(limit is not None for limit in limits):
            merged[name] = min(limit for limit in limits if limit is not None)
    return Capabilities(merged)


def judge(call: Call, capabilities: Capabilities) -> Lossy[Call]:
    """La llamada sin lo que el modelo no admite, y lo que se pierde así."""
    losses = Losses()
    if call.tools and capabilities.feature("tools") is False:
        losses.add("tools", Effect.CONTRACT)
    if capabilities.feature("images") is False and _has_images(call):
        losses.add("imágenes", Effect.CONTRACT)
    wanted = call.response_format
    if wanted and wanted.schema is not None and capabilities.feature("json_schema") is False:
        losses.add("json_schema", Effect.CONTRACT)
    if capabilities.feature("temperature") is False:
        for name in ("temperature", "top_p"):
            if getattr(call, name) is not None:
                losses.add(name, Effect.STYLE)
        call = replace(call, temperature=None, top_p=None)
    return Lossy(call, tuple(losses))


def overflow(call: Call, capabilities: Capabilities) -> str | None:
    """El parámetro que con seguridad no cabe, o ``None``. No recorta ni resume nada."""
    most = capabilities.limit("max_output_tokens")
    asked = call.max_output_tokens
    if most is not None and asked is not None and asked > most:
        return "max_tokens"
    if (window := capabilities.limit("context_window")) is None:
        return None
    if asked is not None and asked > window:
        return "max_tokens"
    if estimate(call) + (asked or 0) > window:
        return "messages"
    return None


def estimate(call: Call) -> int:
    """Tokens de entrada, por debajo de los reales. Las imágenes no cuentan."""
    size = 0
    for message in call.messages:
        for block in message.content:
            size += _bytes(block)
    for tool in call.tools:
        size += len(tool.name.encode()) + len((tool.description or "").encode())
        size += len(json.dumps(tool.parameters or {}).encode())
    return size // BYTES_PER_TOKEN


def _bytes(block: object) -> int:
    match block:
        case Text(text) | Reasoning(text) | Refusal(text):
            return len(text.encode())
        case ToolCall(_, name, arguments):
            return len(name.encode()) + len(arguments.encode())
        case ToolResult(_, content):
            return sum(_bytes(part) for part in content)
        case Opaque(_, data):
            return len(json.dumps(data).encode())
    return 0


def _has_images(call: Call) -> bool:
    for message in call.messages:
        for block in message.content:
            if isinstance(block, Image):
                return True
            if isinstance(block, ToolResult) and any(isinstance(p, Image) for p in block.content):
                return True
    return False


def written(declared: Mapping[str, bool | int]) -> list[str]:
    """Para el registro de auditoría: ``tools=false``, ``context_window=8192``."""
    return [f"{name}={json.dumps(value)}" for name, value in sorted(declared.items())]


def read(fields: Mapping[str, object]) -> dict[str, bool | int]:
    """Lo declarado, comprobado. ``ValueError`` dice qué falla."""
    found: dict[str, bool | int] = {}
    for name, value in fields.items():
        if name in FEATURES:
            if not isinstance(value, bool):
                raise ValueError(f"{name} es true o false")
            found[name] = value
        elif name in LIMITS:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} es un número entero de tokens, mayor que cero")
            found[name] = value
        else:
            raise ValueError(f"no se conoce la capacidad {name}")
    return found
