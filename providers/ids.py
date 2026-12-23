"""Identificadores de llamada cuando el proveedor no los da o no admite los de otro."""

import hashlib
import re

PREFIX = "kron_"
SAFE = re.compile(r"[a-zA-Z0-9_-]+")


def invented(*seed: object) -> str:
    """Siempre el mismo para la misma llamada: repetir una lectura no cambia la conversación."""
    return PREFIX + hashlib.sha256(repr(seed).encode()).hexdigest()[:24]


def safe(identifier: str) -> str:
    return identifier if SAFE.fullmatch(identifier) else invented(identifier)
