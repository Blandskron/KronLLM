"""T2-09: el catálogo de modelos, con fecha y origen, y cómo se mezcla con lo declarado."""

from datetime import date
from urllib.parse import urlsplit

import pytest

from protocol.model import Call, Message, Text, Tool
from providers.capabilities import Capabilities, cataloged, common, judge, overflow, read
from providers.known import CATALOG, Known, lookup
from providers.profiles import PROFILES

ASK = (Message("user", (Text("hola"),)),)
# Solo la documentación del propio proveedor cuenta como origen.
OFFICIAL = {
    "anthropic": "platform.claude.com",
    "openai": "developers.openai.com",
    "deepseek": "api-docs.deepseek.com",
    "mistral": "docs.mistral.ai",
}


@pytest.mark.parametrize("entry", CATALOG, ids=lambda entry: entry.models[0])
def test_each_entry_says_where_and_when_it_was_read(entry: Known) -> None:
    assert read(entry.values) == dict(entry.values)
    assert entry.origin.checked <= date.today()
    url = urlsplit(entry.origin.url)
    for kind in entry.kinds:
        assert kind in PROFILES
        assert url.scheme == "https"
        assert url.hostname == OFFICIAL[kind]


def test_a_name_is_known_once_per_kind() -> None:
    names = [(kind, model) for entry in CATALOG for kind in entry.kinds for model in entry.models]
    assert len(names) == len(set(names))


def test_the_catalog_fills_what_nobody_declared() -> None:
    found = Capabilities({}, cataloged("anthropic", "claude-opus-5-6"))
    assert found.feature("tools") is True
    assert found.limit("max_output_tokens") == 128_000
    assert found.declared_limit("max_output_tokens") is None
    shown = found.known()["context_window"]
    assert shown == {
        "value": 1_000_000,
        "source": "catalog",
        "checked": "2026-12-30",
        "url": "https://platform.claude.com/docs/en/about-claude/models/overview",
    }


def test_what_is_declared_wins_over_the_catalog() -> None:
    found = Capabilities({"tools": False}, cataloged("openai", "gpt-5.4-2026-03-05"))
    assert found.feature("tools") is False
    assert found.known()["tools"] == {"value": False, "source": "declared"}
    judged = judge(Call(ASK, (Tool("f"),)), found)
    assert judged.losses


def test_an_unknown_model_or_kind_stays_unknown() -> None:
    assert lookup("ollama", "claude-opus-5-6") is None
    assert cataloged("openai", "gpt-desconocido") == {}
    # DeepSeek no da esquemas, pero eso lo dice su perfil: el catálogo no lo afirma.
    assert "json_schema" not in cataloged("deepseek", "deepseek-v4-pro")


def test_the_catalog_limits_what_surely_does_not_fit() -> None:
    found = Capabilities({}, cataloged("anthropic", "claude-haiku-5-5"))
    assert overflow(Call(ASK, max_output_tokens=128_001), found) == "max_tokens"
    assert overflow(Call(ASK, max_output_tokens=128_000), found) is None


def test_in_common_it_stays_a_catalog_fact_only_if_nobody_declared_it() -> None:
    opus = Capabilities({}, cataloged("anthropic", "claude-opus-5-6"))
    gpt = Capabilities({}, cataloged("openai", "gpt-6.3-astra"))
    mixed = common([opus, gpt]).known()
    assert mixed["tools"] == {
        "value": True,
        "source": "catalog",
        "checked": "2026-12-30",
        "url": "https://platform.claude.com/docs/en/about-claude/models/overview",
    }
    assert mixed["context_window"] == mixed["tools"] | {"value": 1_000_000}
    assert "json_schema" not in mixed  # Anthropic no lo dice en esa página
    declared = common([opus, Capabilities({"tools": True})]).known()
    assert declared["tools"] == {"value": True, "source": "declared"}
    assert "context_window" not in declared
