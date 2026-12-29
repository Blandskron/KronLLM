"""``/embeddings`` de OpenAI y sus compatibles.

Fuentes, consultadas el 2026-12-27: el esquema de https://github.com/openai/openai-openapi y, para
el orden de los bytes, https://github.com/ollama/ollama/blob/main/openai/openai.go.
"""

import base64
import math
import sys
from array import array

from protocol.embeddings import Embed, Embeddings
from protocol.model import Effect, Losses, Lossy, Usage
from protocol.reading import (
    Json,
    Malformed,
    Object,
    as_count,
    as_list,
    as_number,
    as_object,
    as_text,
)
from providers.chat_completions import OPENAI, Dialect


def build_request(embed: Embed, model: str, dialect: Dialect = OPENAI) -> Lossy[Object]:
    losses = Losses()
    body: Object = {"model": model, "input": list(embed.texts)}
    if embed.dimensions is not None:
        if "dimensions" in dialect.ignores:
            losses.add("dimensions", Effect.CONTRACT)
        else:
            body[dialect.dimensions_field] = embed.dimensions
    if dialect.base64_vectors:
        body["encoding_format"] = "base64"
    return Lossy(body, tuple(losses))


def parse_response(body: Object, embed: Embed) -> Embeddings:
    """Comprueba que haya un vector por texto: uno de menos los emparejaría mal sin avisar."""
    data = as_list(body.get("data"), "data")
    found: dict[int, bytes] = {}
    for position, value in enumerate(data):
        entry = as_object(value, "data")
        index = as_count(entry.get("index"), "index")
        found[position if index is None else index] = _vector(entry.get("embedding"))
    if len(data) != len(embed.texts) or found.keys() != set(range(len(data))):
        raise Malformed("data", "un vector por texto")
    vectors = tuple(found[index] for index in range(len(data)))
    sizes = {len(vector) // 4 for vector in vectors}
    if len(sizes) > 1 or (embed.dimensions is not None and sizes - {embed.dimensions}):
        raise Malformed("embedding", "el tamaño pedido")
    usage = as_object(body.get("usage") or {}, "usage")
    read = as_count(usage.get("prompt_tokens"), "usage.prompt_tokens")
    return Embeddings(as_text(body.get("model"), "model"), vectors, Usage(input=read, output=0))


def _vector(value: Json) -> bytes:
    """En base64 o como lista: hay compatibles que no miran lo que se les pide."""
    wrong = Malformed("embedding", "un vector de números")
    numbers = array("f")
    try:
        if isinstance(value, str):
            numbers.frombytes(base64.b64decode(value, validate=True))
            if sys.byteorder == "big":
                numbers.byteswap()
        else:
            for item in as_list(value, "embedding"):
                if (number := as_number(item, "embedding")) is None:
                    raise wrong
                numbers.append(number)
    except ValueError, OverflowError:
        raise wrong from None
    # La suma se hace en 64 bits: solo deja de ser finita si algún número no lo es.
    if not numbers or not math.isfinite(sum(numbers)):
        raise wrong
    if sys.byteorder == "big":
        numbers.byteswap()
    return numbers.tobytes()
