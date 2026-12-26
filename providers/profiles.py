"""Qué distingue a cada proveedor compatible con OpenAI. Añadir uno no toca nada más.

Consultado el 2026-12-26. Todos listan sus modelos en ``GET …/models`` y se autentican con
``Authorization: Bearer``:

- OpenAI: el esquema de https://github.com/openai/openai-openapi
- Groq: https://console.groq.com/docs/api-reference y https://github.com/groq/groq-python
- Ollama: https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx
"""

from collections.abc import Mapping
from dataclasses import dataclass

from core.net import Request
from core.secret import Secret
from protocol.reading import Malformed, as_list, as_object, as_text, loads


@dataclass(frozen=True)
class Profile:
    # ``None`` si depende de cada instalación.
    base_url: str | None = None
    needs_credential: bool = False


PROFILES: Mapping[str, Profile] = {
    "openai": Profile("https://api.openai.com/v1", needs_credential=True),
    "groq": Profile("https://api.groq.com/openai/v1", needs_credential=True),
    # No mira la credencial, pero un proxy delante puede pedirla.
    "ollama": Profile(),
    "openai-compatible": Profile(),
}


def headers(credential: Secret[str] | None) -> dict[str, str | Secret[str]]:
    if credential is None:
        return {}
    return {"Authorization": Secret(f"Bearer {credential.reveal()}")}


def list_models(base_url: str, credential: Secret[str] | None) -> Request:
    """No genera nada, así que no se cobra."""
    return Request("GET", f"{base_url}/models", headers(credential))


def read_models(body: bytes) -> frozenset[str] | None:
    """Los identificadores, o ``None`` si la respuesta no es una lista de modelos."""
    try:
        answer = as_object(loads(body, "models"), "models")
        if "data" not in answer:
            return None
        models = as_list(answer["data"], "data")  # Ollama vacío responde ``null``
        return frozenset(as_text(as_object(model, "data").get("id"), "id") for model in models)
    except Malformed:
        return None
