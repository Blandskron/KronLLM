"""``/v1/embeddings`` como la de OpenAI. Mismo esquema que ``providers.embeddings``."""

import base64
import struct

from gateway.chat_completions import Unsupported, only
from protocol.embeddings import Embed, Embeddings
from protocol.reading import (
    Json,
    Malformed,
    Object,
    as_count,
    as_list,
    as_optional_text,
    as_text,
)

FIELDS = ("model", "input", "dimensions", "encoding_format")
MAX_TEXTS = 2048


def parse_request(body: Object) -> tuple[str, Embed, bool]:
    """El modelo pedido, los textos y si los vectores vuelven en base64."""
    only(body, "", *FIELDS)
    given = body.get("input")
    entries = [given] if isinstance(given, str) else as_list(given, "input")
    if not 0 < len(entries) <= MAX_TEXTS:
        raise Malformed("input", f"entre 1 y {MAX_TEXTS} textos")
    if any(isinstance(entry, int | list) for entry in entries):
        # Los números de un modelo no significan nada para otro, y el alias puede cambiar.
        raise Unsupported("input")
    texts = tuple(as_text(entry, "input") for entry in entries)
    if not all(texts):
        raise Malformed("input", "textos que no estén vacíos")
    dimensions = as_count(body.get("dimensions"), "dimensions")
    if dimensions == 0:
        raise Malformed("dimensions", "al menos 1")
    form = as_optional_text(body.get("encoding_format"), "encoding_format") or "float"
    if form not in {"float", "base64"}:
        raise Malformed("encoding_format", "float o base64")
    return as_text(body.get("model"), "model"), Embed(texts, dimensions), form == "base64"


def _vector(vector: bytes, in_base64: bool) -> Json:
    if in_base64:
        return base64.b64encode(vector).decode()
    return list(struct.unpack(f"<{len(vector) // 4}f", vector))


def build_response(found: Embeddings, model: str, in_base64: bool) -> Object:
    data: list[Json] = [
        {"object": "embedding", "index": index, "embedding": _vector(vector, in_base64)}
        for index, vector in enumerate(found.vectors)
    ]
    built: Object = {"object": "list", "data": data, "model": model}
    if (used := found.usage.input) is not None:
        built["usage"] = {"prompt_tokens": used, "total_tokens": used}
    return built
