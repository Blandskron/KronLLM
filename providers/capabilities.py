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
from providers.known import Origin, lookup

# Sí o no.
FEATURES = ("tools", "images", "json_schema", "temperature")
# Tokens.
LIMITS = ("context_window", "max_output_tokens")
# Ningún tokenizador conocido junta tantos bytes por token en un texto normal. Dividir por un número
# alto da una cuenta por debajo de la real: solo rechaza lo que con seguridad no cabe.
BYTES_PER_TOKEN = 16


class Source(StrEnum):
    """De dónde sale un dato: de quien administra (en ``kronllm.toml``) o del catálogo (T2-09)."""

    DECLARED = "declared"
    CATALOG = "catalog"


Value = bool | int


@dataclass(frozen=True)
class Capabilities:
    declared: Mapping[str, Value] = field(default_factory=dict)
    # Del catálogo, con su origen. Lo declarado manda.
    cataloged: Mapping[str, tuple[Value, Origin]] = field(default_factory=dict)

    def _value(self, name: str) -> Value | None:
        if name in self.declared:
            return self.declared[name]
        found = self.cataloged.get(name)
        return found[0] if found else None

    def feature(self, name: str) -> bool | None:
        value = self._value(name)
        return value if isinstance(value, bool) else None

    def limit(self, name: str) -> int | None:
        value = self._value(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def declared_limit(self, name: str) -> int | None:
        """Solo lo que dijo quien administra: para reservar presupuesto sin suponer lo máximo."""
        value = self.declared.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _about(self, name: str) -> tuple[Value, Origin | None] | None:
        if name in self.declared:
            return self.declared[name], None
        return self.cataloged.get(name)

    def known(self) -> Object:
        """Para quien pregunta: cada dato con su origen. Lo desconocido no aparece."""
        found: Object = {}
        for name in (*FEATURES, *LIMITS):
            if (about := self._about(name)) is None:
                continue
            value, origin = about
            if origin is None:
                found[name] = {"value": value, "source": str(Source.DECLARED)}
            else:
                found[name] = {
                    "value": value,
                    "source": str(Source.CATALOG),
                    "checked": origin.checked.isoformat(),
                    "url": origin.url,
                }
        return found


UNKNOWN = Capabilities()


def cataloged(kind: str, model: str) -> Mapping[str, tuple[Value, Origin]]:
    """Lo que el catálogo sabe de ese modelo, dato a dato."""
    if (entry := lookup(kind, model)) is None:
        return {}
    return {name: (value, entry.origin) for name, value in entry.values.items()}


def common(found: Sequence[Capabilities]) -> Capabilities:
    """Lo que vale para todos: un sí o un no si todos lo dicen igual; de un límite, el menor.

    Un dato queda como del catálogo solo si ningún destino lo declaró.
    """
    declared: dict[str, Value] = {}
    listed: dict[str, tuple[Value, Origin]] = {}

    def keep(name: str, chosen: Capabilities, value: Value) -> None:
        if all(
            name in capabilities.cataloged and name not in capabilities.declared
            for capabilities in found
        ):
            listed[name] = (value, chosen.cataloged[name][1])
        else:
            declared[name] = value

    for name in FEATURES:
        values = {capabilities.feature(name) for capabilities in found}
        if len(values) == 1 and (value := values.pop()) is not None:
            keep(name, found[0], value)
    for name in LIMITS:
        limits = [(capabilities.limit(name), capabilities) for capabilities in found]
        if limits and all(limit is not None for limit, _ in limits):
            most, chosen = min(
                ((limit, c) for limit, c in limits if limit is not None), key=lambda pair: pair[0]
            )
            keep(name, chosen, most)
    return Capabilities(declared, listed)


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
