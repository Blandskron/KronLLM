"""T2-07: adaptación HTTP nativa de Gemini, sin credenciales ni servicios reales."""

import json
import struct
from typing import Any

import pytest
from samples import GEMINI_HARD, GEMINI_STREAM, ask, follow, pieces, result, sse
from serving import Serve, a_server, an_instance  # noqa: F401
from test_sending import CREDENTIAL, convert, send
from upstream import SSE, Reply, Upstream

from catalog.connection import Outcome, check_connection
from catalog.services import save_alias, save_provider
from core.secret import Secret
from gateway.attempt import CannotExpress
from protocol.embeddings import Embed
from protocol.failure import Kind, UpstreamFailure
from protocol.model import Call, Effect, JsonFormat, Loss, Stop, Text, Usage
from providers.adapter import Target
from providers.profiles import PROFILES, is_listed, list_models
from tenancy.models import Organization


def reply(body: Any, status: int = 200) -> Reply:
    return Reply(status, body=json.dumps(body).encode())


def answer() -> dict[str, Any]:
    return {
        "responseId": "r",
        "modelVersion": "gemini-simulado",
        "candidates": [{"content": {"parts": [{"text": "Hola"}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 2},
    }


def test_native_chat_and_json_format(upstream: Upstream) -> None:
    upstream.reply(reply(answer()))
    response = send(upstream, "gemini", Call(ask().messages, response_format=JsonFormat()))
    assert response.content == (Text("Hola"),)
    assert response.stop is Stop.END
    assert response.usage == Usage(input=7, output=2)
    (request,) = upstream.requests
    assert request.path == "/v1/models/modelo:generateContent"
    assert request.headers["x-goog-api-key"] == CREDENTIAL
    assert "authorization" not in request.headers
    assert CREDENTIAL not in request.path
    assert "model" not in request.json()
    assert request.json()["generationConfig"]["responseMimeType"] == "application/json"


@pytest.mark.parametrize("seed", range(3))
def test_sse_uses_native_path_and_preserves_usage(upstream: Upstream, seed: int) -> None:
    upstream.reply(Reply(headers=SSE, chunks=pieces(sse(GEMINI_STREAM), seed)))
    response = send(upstream, "gemini", ask(), streaming=True)
    assert response.stop is Stop.END
    assert response.usage == Usage(input=4, output=15, reasoning=9)
    assert response.content[-1].extensions["gemini"]["thoughtSignature"] == "U2lnbmF0dXJlQw=="  # type: ignore[union-attr]
    assert upstream.requests[0].path == "/v1/models/modelo:streamGenerateContent?alt=sse"


def test_signed_tool_turn_round_trips(upstream: Upstream) -> None:
    upstream.reply(reply(GEMINI_HARD), reply(answer()))
    first = send(upstream, "gemini", ask())
    assert first.stop is Stop.TOOL_CALLS
    send(upstream, "gemini", follow(first, result("fc1"), result("fc2")))
    sent = upstream.requests[1].json()["contents"]
    original: Any = GEMINI_HARD
    assert sent[1]["parts"] == original["candidates"][0]["content"]["parts"]
    assert [part["functionResponse"]["id"] for part in sent[2]["parts"]] == ["fc1", "fc2"]


def test_documented_sampling_ignores_are_reported() -> None:
    adapter = PROFILES["gemini"].adapter
    target = Target("https://generativelanguage.googleapis.com/v1beta", "models/gemini-3.8-flash")
    sent = adapter.chat(Call(ask().messages, temperature=0.2, top_p=0.9), target)
    assert sent.value.url.endswith("/models/gemini-3.8-flash:generateContent")
    assert "generationConfig" not in json.loads(sent.value.body)
    assert set(sent.losses) == {Loss("temperature", Effect.STYLE), Loss("top_p", Effect.STYLE)}


def test_unsafe_model_is_never_sent(upstream: Upstream) -> None:
    adapter = PROFILES["gemini"].adapter
    from test_sending import QUICK, run

    from gateway import attempt

    target = Target(f"{upstream.url}/v1", "../otro?key=x", Secret(CREDENTIAL))
    with pytest.raises(CannotExpress, match="model"):
        run(upstream, lambda out: attempt.complete(out, adapter, target, ask(), QUICK))
    assert not upstream.requests


def test_native_embeddings_keep_order_dimensions_and_usage(upstream: Upstream) -> None:
    upstream.reply(
        reply(
            {
                "embeddings": [{"values": [1, 2]}, {"values": [3, 4]}],
                "usageMetadata": {"promptTokenCount": 10},
            }
        )
    )
    found = convert(upstream, "gemini", Embed(("uno", "dos"), 2))
    assert found.vectors == (struct.pack("<2f", 1, 2), struct.pack("<2f", 3, 4))
    assert found.usage == Usage(input=10, output=0)
    (request,) = upstream.requests
    assert request.path == "/v1/models/modelo:batchEmbedContents"
    requests = request.json()["requests"]
    assert [entry["content"]["parts"][0]["text"] for entry in requests] == ["uno", "dos"]
    assert all(entry["model"] == "models/modelo" for entry in requests)
    assert requests[0]["embedContentConfig"] == {"autoTruncate": False, "outputDimensionality": 2}


def test_embedding_usage_unknown_when_omitted(upstream: Upstream) -> None:
    upstream.reply(reply({"embeddings": [{"values": [1, 2]}]}))
    assert convert(upstream, "gemini", Embed(("uno",))).usage.input is None


@pytest.mark.parametrize("vectors", [[], [{"values": [1]}], [{"values": [1]}, {"values": []}]])
def test_bad_vectors_are_uncertain(upstream: Upstream, vectors: Any) -> None:
    upstream.reply(reply({"embeddings": vectors}))
    with pytest.raises(UpstreamFailure) as caught:
        convert(upstream, "gemini", Embed(("uno", "dos"), 2))
    assert caught.value.kind is Kind.UNCERTAIN


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        (400, "INVALID_ARGUMENT", Kind.REJECTED),
        (401, "UNAUTHENTICATED", Kind.CREDENTIAL),
        (402, "FAILED_PRECONDITION", Kind.QUOTA),
        (403, "PERMISSION_DENIED", Kind.CREDENTIAL),
        (404, "NOT_FOUND", Kind.NOT_FOUND),
        (429, "RESOURCE_EXHAUSTED", Kind.RATE_LIMITED),
        (500, "INTERNAL", Kind.SERVER),
        (503, "UNAVAILABLE", Kind.OVERLOADED),
        (504, "DEADLINE_EXCEEDED", Kind.UNCERTAIN),
    ],
)
def test_errors_are_normalized_without_private_message(
    upstream: Upstream, status: int, code: str, kind: Kind
) -> None:
    upstream.reply(reply({"error": {"status": code, "message": CREDENTIAL}}, status))
    with pytest.raises(UpstreamFailure) as caught:
        send(upstream, "gemini", ask())
    assert caught.value.kind is kind
    assert caught.value.code == code
    assert CREDENTIAL not in str(caught.value)


def test_invalid_key_in_400_is_credential(upstream: Upstream) -> None:
    upstream.reply(
        reply(
            {"error": {"status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}},
            400,
        )
    )
    with pytest.raises(UpstreamFailure) as caught:
        send(upstream, "gemini", ask())
    assert caught.value.kind is Kind.CREDENTIAL


def test_profile_model_listing_and_safe_credential() -> None:
    profile = PROFILES["gemini"]
    assert profile.base_url == "https://generativelanguage.googleapis.com/v1beta"
    assert profile.needs_credential
    request = list_models(profile, profile.base_url, Secret(CREDENTIAL))
    assert request.url.endswith("/models?pageSize=1000")
    assert isinstance(request.headers["x-goog-api-key"], Secret)
    assert CREDENTIAL not in repr(request)
    assert profile.models_reader(b'{"models":[{"name":"models/gemini-simulado"}]}') == frozenset(
        {"gemini-simulado"}
    )
    assert is_listed("gemini", "models/gemini-simulado", {"gemini-simulado"})
    assert profile.models_reader(b'{"models":[],"nextPageToken":"more"}') is None
    assert profile.models_reader(b'{"data":[]}') is None


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_gateway_and_catalog_use_native_profile(
    mine: Organization,
    serve: Serve,
    upstream: Upstream,
) -> None:
    save_provider(
        mine, "google", "gemini", base_url=f"{upstream.url}/v1beta", credential=Secret(CREDENTIAL)
    )
    save_alias(mine, "gem", provider="google", model="gemini-simulado")
    upstream.reply(reply({"models": [{"name": "models/gemini-simulado"}]}))
    connection = check_connection(mine, "google")
    assert connection.outcome is Outcome.OK
    assert connection.models == {"gemini-simulado"}
    assert upstream.requests[0].path == "/v1beta/models?pageSize=1000"
    upstream.reply(reply(answer()))
    response = serve().ask("gem")
    assert response.status == 200
    assert response.json()["choices"][0]["message"]["content"] == "Hola"
    assert response.json()["model"] == "gem"
    assert upstream.requests[1].path == "/v1beta/models/gemini-simulado:generateContent"

    upstream.reply(
        reply({"embeddings": [{"values": [1, 2]}], "usageMetadata": {"promptTokenCount": 3}})
    )
    vectors = serve().send(
        "POST",
        "/v1/embeddings",
        {"model": "gem", "input": "texto", "dimensions": 2, "encoding_format": "base64"},
    )
    assert vectors.status == 200
    assert vectors.json()["data"][0]["embedding"] == "AACAPwAAAEA="
    assert vectors.json()["usage"]["prompt_tokens"] == 3
    assert upstream.requests[2].path == "/v1beta/models/gemini-simulado:batchEmbedContents"
