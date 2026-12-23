"""Leer JSON que viene de fuera sin fiarse de su forma.

Los errores dicen **dónde** está el problema, nunca qué valor había: ese valor puede ser un prompt.
"""

import json
import math

type Json = bool | int | float | str | list[Json] | dict[str, Json] | None
type Object = dict[str, Json]


class ProtocolError(Exception):
    """Base de los errores de traducción. Su texto nunca lleva contenido."""


class Malformed(ProtocolError):
    """Un dato no tiene la forma que exige su protocolo."""

    def __init__(self, where: str, expected: str) -> None:
        super().__init__(f"{where}: se esperaba {expected}")
        self.where = where


def _finite(text: str) -> float:
    if math.isfinite(number := float(text)):
        return number
    raise ValueError


def _no_constant(_: str) -> Json:
    raise ValueError


def loads(text: str | bytes, where: str) -> Json:
    """JSON estricto: sin ``NaN``, infinitos ni anidamiento capaz de agotar la pila."""
    try:
        value: Json = json.loads(text, parse_float=_finite, parse_constant=_no_constant)
    except ValueError, RecursionError:
        # «from None»: el error original contiene el texto que no se pudo leer.
        raise Malformed(where, "JSON válido") from None
    return value


def dumps(value: Json) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def wire(value: Json) -> bytes:
    """Para enviar. Escapa lo que no es ASCII: un sustituto suelto rompería UTF-8."""
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode("ascii")


def as_object(value: Json, where: str) -> Object:
    if isinstance(value, dict):
        return value
    raise Malformed(where, "un objeto")


def as_list(value: Json, where: str) -> list[Json]:
    """Una lista. Ausente o nula es vacía."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    raise Malformed(where, "una lista")


def as_text(value: Json, where: str) -> str:
    if isinstance(value, str):
        return value
    raise Malformed(where, "un texto")


def as_optional_text(value: Json, where: str) -> str | None:
    return None if value is None else as_text(value, where)


def as_bool(value: Json, where: str) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise Malformed(where, "verdadero o falso")


def as_count(value: Json, where: str) -> int | None:
    """Un entero no negativo. Ausente es desconocido, no cero."""
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise Malformed(where, "un entero no negativo")


def as_number(value: Json, where: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value
    raise Malformed(where, "un número")
