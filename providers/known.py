"""Lo que admiten los modelos más usados, leído en la documentación de cada proveedor (T2-09).

Cada dato lleva de dónde sale y cuándo se leyó. Lo que la página no dice no aparece: sigue
siendo desconocido y decide el proveedor (ADR-08). Lo que declara quien administra manda sobre
esto. «128K» y «1M» se leen como 128 000 y 1 000 000: si el proveedor contaba de 1024 en 1024, el
límite queda un poco por debajo del real, nunca por encima.

Antes de cambiar una cifra, léela otra vez en su página y cambia la fecha.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Origin:
    url: str
    checked: date


@dataclass(frozen=True)
class Known:
    # Tipos de proveedor (``providers.profiles``) que sirven estos modelos con este nombre.
    kinds: tuple[str, ...]
    models: tuple[str, ...]
    values: Mapping[str, bool | int]
    origin: Origin


_ANTHROPIC = Origin(
    "https://platform.claude.com/docs/en/about-claude/models/overview", date(2026, 12, 30)
)
# Todos los actuales: texto e imágenes, herramientas, 1M de contexto y 128K de salida.
_CLAUDE = {"tools": True, "images": True, "context_window": 1_000_000, "max_output_tokens": 128_000}

_GPT_6_3_ASTRA = Origin(
    "https://developers.openai.com/api/docs/models/gpt-6.3-astra", date(2026, 12, 30)
)
_GPT_5_4 = Origin("https://developers.openai.com/api/docs/models/gpt-5.4", date(2026, 12, 30))
_GPT = {
    "tools": True,
    "images": True,
    "json_schema": True,
    "context_window": 1_050_000,
    "max_output_tokens": 128_000,
}

_DEEPSEEK = Origin("https://api-docs.deepseek.com/quick_start/pricing", date(2026, 12, 30))
# Su esquema JSON lo rechaza el perfil ``deepseek`` antes de enviar: solo admite ``json_object``.
_DEEPSEEK_BOTH = {"tools": True, "context_window": 1_000_000, "max_output_tokens": 384_000}

_MISTRAL_LARGE = Origin("https://docs.mistral.ai/models/mistral-large-4-0", date(2026, 12, 30))

CATALOG: tuple[Known, ...] = (
    Known(("anthropic",), ("claude-fable-5-2",), _CLAUDE, _ANTHROPIC),
    Known(("anthropic",), ("claude-opus-5-6",), _CLAUDE, _ANTHROPIC),
    Known(("anthropic",), ("claude-sonnet-5-6",), _CLAUDE, _ANTHROPIC),
    Known(("anthropic",), ("claude-haiku-5-5",), _CLAUDE, _ANTHROPIC),
    Known(("openai",), ("gpt-6.3-astra",), _GPT, _GPT_6_3_ASTRA),
    Known(("openai",), ("gpt-5.4", "gpt-5.4-2026-03-05"), _GPT, _GPT_5_4),
    Known(("deepseek",), ("deepseek-flash",), {**_DEEPSEEK_BOTH, "images": True}, _DEEPSEEK),
    Known(("deepseek",), ("deepseek-v4-pro",), {**_DEEPSEEK_BOTH, "images": False}, _DEEPSEEK),
    Known(
        ("mistral",),
        ("mistral-large-4-0",),
        {"tools": True, "images": True, "json_schema": True, "context_window": 1_000_000},
        _MISTRAL_LARGE,
    ),
)

_INDEX: Mapping[tuple[str, str], Known] = {
    (kind, model): entry for entry in CATALOG for kind in entry.kinds for model in entry.models
}


def lookup(kind: str, model: str) -> Known | None:
    """Lo que se sabe del modelo con ese nombre en ese tipo de proveedor, o ``None``."""
    return _INDEX.get((kind, model))
