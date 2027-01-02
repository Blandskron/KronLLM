"""Qué distingue a cada proveedor: una entrada de datos por proveedor. Añadir uno no toca nada más.

La mayoría usa ``GET …/models`` y ``Authorization: Bearer``. Gemini usa su propia cabecera y lista.
Anthropic, con su propio adaptador, en ``providers.anthropic``. Consultados el 2026-12-26:

- OpenAI: el esquema de https://github.com/openai/openai-openapi
- Groq: https://console.groq.com/docs/api-reference y https://github.com/groq/groq-python
- Ollama: https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx

Y el 2026-12-29, junto a cada uno: Azure OpenAI, Mistral, DeepSeek, Hugging Face, vLLM y LM Studio.
"""

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field

from core.net import Request
from core.secret import Secret
from protocol.reading import Malformed, as_list, as_object, as_text, loads
from providers import anthropic, gemini
from providers.adapter import Adapter
from providers.chat_completions import Dialect
from providers.compatible import Compatible, headers


def read_openai_models(body: bytes) -> frozenset[str] | None:
    """Los identificadores, o ``None`` si la respuesta no es una lista de modelos."""
    try:
        answer = as_object(loads(body, "models"), "models")
        if "data" not in answer:
            return None
        models = as_list(answer["data"], "data")  # Ollama vacío responde ``null``
        return frozenset(as_text(as_object(model, "data").get("id"), "id") for model in models)
    except Malformed:
        return None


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
    credential_headers: Callable[[Secret[str] | None], dict[str, str | Secret[str]]] = headers
    models_reader: Callable[[bytes], frozenset[str] | None] = read_openai_models
    model_prefix: str = ""
    # ``False`` si lo que se pide no sale en esa lista, y no se puede comprobar.
    lists_what_is_asked: bool = True
    # Lo que va tras él en el nombre del modelo elige quién lo ejecuta, y la lista no lo lleva.
    routing_separator: str | None = None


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

# Azure OpenAI, API v1 (2026-12-29):
# https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle y su esquema
# OpenAI.v1 de https://github.com/Azure/azure-rest-api-specs, que acepta la clave en
# ``authorization``. Se pide por despliegue, y ``/models`` lista modelos, no despliegues.
AZURE = Dialect("azure")
# https://docs.mistral.ai/api/endpoint/chat y …/embeddings (2026-12-29). La semilla y el tamaño
# tienen otro nombre; ``stream_options`` no lo documenta, pero cada fragmento puede traer ``usage``.
# El razonamiento llega dentro del contenido, no en un campo aparte.
MISTRAL = Dialect(
    "mistral",
    max_tokens_field="max_tokens",
    seed_field="random_seed",
    dimensions_field="output_dimension",
    asks_stream_usage=False,
)
# https://api-docs.deepseek.com/api/create-chat-completion y …/guides/thinking_mode (2026-12-29).
# Con herramientas hay que devolverle ``reasoning_content``, y eso hace ``origin``. Del formato,
# solo ``json_object``. No tiene embeddings.
DEEPSEEK = Dialect(
    "deepseek",
    reasoning_field="reasoning_content",
    max_tokens_field="max_tokens",
    ignores=frozenset({"json_schema"}),
    base64_vectors=False,
)
# https://huggingface.co/docs/inference-providers/tasks/chat-completion y …/hub-api (2026-12-29).
# Sus embeddings no van por ``/v1``.
HUGGING_FACE = Dialect("huggingface", max_tokens_field="max_tokens", base64_vectors=False)
# https://github.com/vllm-project/vllm: docs/features/reasoning_outputs.md, que dice ``reasoning``,
# y su ``ChatCompletionRequest``, que acepta ``max_completion_tokens`` (2026-12-29). La clave es
# opcional (``--api-key``) y va como Bearer.
VLLM = Dialect("vllm", reasoning_field="reasoning")
# https://lmstudio.ai/docs/developer/openai-compat (2026-12-29). La clave es opcional y va como
# Bearer: https://lmstudio.ai/docs/developer/core/authentication.
LM_STUDIO = Dialect("lmstudio", max_tokens_field="max_tokens", base64_vectors=False)

PROFILES: Mapping[str, Profile] = {
    "openai": Profile(Compatible(), "https://api.openai.com/v1", needs_credential=True),
    "groq": Profile(Compatible(GROQ), "https://api.groq.com/openai/v1", needs_credential=True),
    # No mira la credencial, pero un proxy delante puede pedirla.
    # https://github.com/ollama/ollama/blob/main/docs/api.md#model-names (2026-12-27).
    "ollama": Profile(Compatible(OLLAMA), default_tag="latest"),
    "openai-compatible": Profile(Compatible(OTHER)),
    "azure-openai": Profile(Compatible(AZURE), needs_credential=True, lists_what_is_asked=False),
    "mistral": Profile(Compatible(MISTRAL), "https://api.mistral.ai/v1", needs_credential=True),
    "deepseek": Profile(Compatible(DEEPSEEK), "https://api.deepseek.com", needs_credential=True),
    "huggingface": Profile(
        Compatible(HUGGING_FACE),
        "https://router.huggingface.co/v1",
        needs_credential=True,
        routing_separator=":",
    ),
    "vllm": Profile(Compatible(VLLM)),
    "lmstudio": Profile(Compatible(LM_STUDIO)),
    "gemini": Profile(
        gemini.GenerateContent(),
        "https://generativelanguage.googleapis.com/v1beta",
        needs_credential=True,
        credential_headers=gemini.headers,
        models_reader=gemini.read_models,
        models_query="?pageSize=1000",
        model_prefix="models/",
    ),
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
    sent = {**profile.credential_headers(credential), **profile.models_headers}
    return Request("GET", f"{base_url}/models{profile.models_query}", sent)


def is_listed(kind: str, model: str, models: Collection[str]) -> bool:
    """Si el modelo está en la lista de su proveedor, que puede nombrarlo con etiqueta."""
    profile = PROFILES.get(kind)
    tag = profile.default_tag if profile else None
    if profile and profile.model_prefix:
        model = model.removeprefix(profile.model_prefix)
    if profile and profile.routing_separator:
        model = model.split(profile.routing_separator, 1)[0]
    return model in models or (tag is not None and f"{model}:{tag}" in models)
