"""Qué distingue a cada proveedor. Añadir uno no toca nada más.

Consultado el 2026-12-26. Todos listan sus modelos en ``GET …/models`` y se autentican con
``Authorization: Bearer``. Anthropic, con su propio adaptador, en ``providers.anthropic``:

- OpenAI: el esquema de https://github.com/openai/openai-openapi
- Groq: https://console.groq.com/docs/api-reference y https://github.com/groq/groq-python
- Ollama: https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from core.net import Request
from core.secret import Secret
from protocol.reading import Malformed, as_list, as_object, as_text, loads
from providers import anthropic
from providers.adapter import Adapter
from providers.chat_completions import Dialect
from providers.compatible import Compatible, headers


@dataclass(frozen=True)
class Profile:
    adapter: Adapter
    # ``None`` si depende de cada instalación.
    base_url: str | None = None
    needs_credential: bool = False
    # La etiqueta que añade a un modelo que se pide sin ella.
    default_tag: str | None = None
    # Para listar sus modelos: lo que pide además de la credencial, y de cuántos en cuántos.
    models_headers: Mapping[str, str] = field(default_factory=dict)
    models_query: str = ""


# Su SDK no conoce ``dimensions``: https://github.com/groq/groq-python (2026-12-27). Un esquema no
# va con streaming ni herramientas: https://console.groq.com/docs/structured-outputs (2026-12-28).
GROQ = Dialect(
    "groq",
    reasoning_field="reasoning",
    ignores=frozenset({"dimensions"}),
    schema_combines=False,
)
# Los campos que lee, en https://github.com/ollama/ollama/blob/main/openai/openai.go (2026-12-28).
# Del formato, solo el esquema; ``strict`` sobra, porque siempre lo impone:
# https://github.com/ollama/ollama/blob/main/docs/capabilities/structured-outputs.mdx (2026-12-28).
OLLAMA = Dialect(
    "ollama",
    reasoning_field="reasoning",
    ignores=frozenset(
        {
            *("tool_choice", "parallel_tool_calls", "strict", "image_url", "detail"),
            "response_format.description",
        }
    ),
)
# ``max_tokens`` es lo que documentan LM Studio, Mistral y DeepSeek (2026-12-27), y base64 no es
# seguro que lo entiendan.
OTHER = Dialect("compatible", max_tokens_field="max_tokens", base64_vectors=False)

PROFILES: Mapping[str, Profile] = {
    "openai": Profile(Compatible(), "https://api.openai.com/v1", needs_credential=True),
    "groq": Profile(Compatible(GROQ), "https://api.groq.com/openai/v1", needs_credential=True),
    # No mira la credencial, pero un proxy delante puede pedirla.
    # https://github.com/ollama/ollama/blob/main/docs/api.md#model-names (2026-12-27).
    "ollama": Profile(Compatible(OLLAMA), default_tag="latest"),
    "openai-compatible": Profile(Compatible(OTHER)),
    "anthropic": Profile(
        anthropic.Messages(),
        "https://api.anthropic.com/v1",
        needs_credential=True,
        models_headers=anthropic.HEADERS,
        models_query="?limit=1000",
    ),
}


def list_models(profile: Profile, base_url: str, credential: Secret[str] | None) -> Request:
    """No genera nada, así que no se cobra."""
    sent = {**headers(credential), **profile.models_headers}
    return Request("GET", f"{base_url}/models{profile.models_query}", sent)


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


def is_listed(kind: str, model: str, models: Collection[str]) -> bool:
    """Si el modelo está en la lista de su proveedor, que puede nombrarlo con etiqueta."""
    profile = PROFILES.get(kind)
    tag = profile.default_tag if profile else None
    return model in models or (tag is not None and f"{model}:{tag}" in models)
