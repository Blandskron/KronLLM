"""Textos convertidos en vectores."""

from dataclasses import dataclass, field

from protocol.model import Usage


@dataclass(frozen=True, slots=True)
class Embed:
    texts: tuple[str, ...]
    dimensions: int | None = None


@dataclass(frozen=True, slots=True)
class Embeddings:
    """Un vector por texto y en su orden, como números de 32 bits *little-endian*.

    Así viajan en base64. Como texto ocupan cuatro veces más, y convertirlos es lo que más tarda.
    """

    model: str
    vectors: tuple[bytes, ...] = field(repr=False)
    usage: Usage = field(default_factory=Usage)
