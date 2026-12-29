"""T2-06: el adaptador de Anthropic envía, recibe y clasifica, contra un proveedor simulado.

La traducción del protocolo se prueba en ``test_canonical.py``; aquí, lo que va por la red.
"""

import json
from typing import Any

import pytest
from samples import ask, pieces, stream
from test_sending import convert, send, target
from upstream import JSON, SSE, Reply, Upstream

from core.secret import Secret
from gateway.attempt import CannotExpress
from protocol.embeddings import Embed
from protocol.failure import Kind, UpstreamFailure
from protocol.model import Call, Effect, Reasoning, Stop, Text, Usage
from providers.anthropic import DEFAULT_MAX_TOKENS, VERSION
from providers.profiles import PROFILES, list_models

CREDENTIAL = "sk-inventada-para-la-prueba"
KIND = "anthropic"


def message(**usage: Any) -> Reply:
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-simulado",
        "content": [{"type": "text", "text": "Hola"}],
        "stop_reason": "end_turn",
        "usage": usage or {"input_tokens": 5, "output_tokens": 2},
    }
    return Reply(body=json.dumps(body).encode())


def test_a_message_goes_with_its_version_and_comes_back(upstream: Upstream) -> None:
    usage = {
        "input_tokens": 5,
        "cache_read_input_tokens": 3,
        "cache_creation_input_tokens": 2,
        "output_tokens": 4,
        "output_tokens_details": {"thinking_tokens": 1},
    }
    upstream.reply(message(**usage))

    response = send(upstream, KIND, ask())

    assert (response.content, response.stop) == ((Text("Hola"),), Stop.END)
    # «input_tokens» no incluye la caché; la suma sí.
    assert response.usage == Usage(input=10, cache_read=3, cache_write=2, output=4, reasoning=1)
    (request,) = upstream.requests
    assert (request.method, request.path) == ("POST", "/v1/messages")
    assert request.headers["authorization"] == f"Bearer {CREDENTIAL}"
    assert request.headers["anthropic-version"] == VERSION
    body = request.json()
    assert (body["model"], body["max_tokens"]) == ("modelo", DEFAULT_MAX_TOKENS)


def test_what_this_version_refuses_is_not_sent_and_is_said(upstream: Upstream) -> None:
    """Con 2026-10-21, ``temperature`` y ``top_p`` son un 400: mejor perderlos y decirlo."""
    upstream.reply(message())
    call = Call(messages=ask().messages, temperature=0.2, top_p=0.9, max_output_tokens=50)

    send(upstream, KIND, call)

    body = upstream.requests[0].json()
    assert {"temperature", "top_p"}.isdisjoint(body)
    assert body["max_tokens"] == 50
    sent = PROFILES[KIND].adapter.chat(call, target(upstream))
    assert {(loss.what, loss.effect) for loss in sent.losses} >= {
        ("temperature", Effect.STYLE),
        ("top_p", Effect.STYLE),
    }


@pytest.mark.parametrize("seed", range(3))
def test_its_published_stream_arrives_whole(upstream: Upstream, seed: int) -> None:
    upstream.reply(Reply(headers=SSE, chunks=pieces(stream("anthropic_text.sse"), seed)))

    response = send(upstream, KIND, ask(), streaming=True)

    assert (response.content, response.stop) == ((Text("Hello!"),), Stop.END)
    assert response.usage == Usage(input=25, output=15)
    assert upstream.requests[0].json()["stream"] is True


def test_its_reasoning_keeps_the_signature(upstream: Upstream) -> None:
    """Sin la firma, el turno siguiente no se podría devolver a Anthropic."""
    upstream.reply(Reply(headers=SSE, chunks=[stream("anthropic_thinking.sse")]))

    response = send(upstream, KIND, ask(), streaming=True)

    reasoning, *_ = response.content
    assert isinstance(reasoning, Reasoning)
    assert str(reasoning.extensions[KIND]["signature"]).startswith("EqQBCgIYAhIM")


FAILURES = {
    (400, "invalid_request_error", ""): Kind.REJECTED,
    (400, "invalid_request_error", "output_config.format: schema not supported"): Kind.FORMAT,
    (401, "authentication_error", ""): Kind.CREDENTIAL,
    (402, "billing_error", ""): Kind.QUOTA,
    (403, "permission_error", ""): Kind.CREDENTIAL,
    (404, "not_found_error", ""): Kind.NOT_FOUND,
    (413, "request_too_large", ""): Kind.REJECTED,
    (429, "rate_limit_error", ""): Kind.RATE_LIMITED,
    (500, "api_error", ""): Kind.SERVER,
    (504, "timeout_error", ""): Kind.UNCERTAIN,
    (529, "overloaded_error", ""): Kind.OVERLOADED,
}


@pytest.mark.parametrize(("answer", "expected"), FAILURES.items(), ids=str)
def test_its_errors_are_classified(
    upstream: Upstream, answer: tuple[int, str, str], expected: Kind
) -> None:
    status, kind, text = answer
    body = {"type": "error", "error": {"type": kind, "message": text or "Fallo"}}
    upstream.always(Reply(status, {**JSON, "Retry-After": "2"}, json.dumps(body).encode()))

    for streaming in (False, True):
        with pytest.raises(UpstreamFailure) as caught:
            send(upstream, KIND, ask(), streaming=streaming)
        found = caught.value
        assert (found.kind, found.status, found.code) == (expected, status, kind)
        assert found.retry_after == 2


def test_a_spend_cap_is_not_solved_by_waiting(upstream: Upstream) -> None:
    error = {"type": "rate_limit_error", "message": "Fallo"}
    error["details"] = {"error_code": "enforced_spend_limit_reached"}  # type: ignore[assignment]
    upstream.reply(Reply(429, JSON, json.dumps({"type": "error", "error": error}).encode()))

    with pytest.raises(UpstreamFailure) as caught:
        send(upstream, KIND, ask())

    assert caught.value.kind is Kind.QUOTA


def test_an_error_inside_the_stream_may_have_been_charged(upstream: Upstream) -> None:
    started = stream("anthropic_text.sse").split(b"event: content_block_delta")[0]
    failed = b'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error"}}\n\n'
    upstream.reply(Reply(headers=SSE, chunks=[started, failed]))

    with pytest.raises(UpstreamFailure) as caught:
        send(upstream, KIND, ask(), streaming=True)

    assert (caught.value.kind, caught.value.code) == (Kind.UNCERTAIN, "overloaded_error")


def test_it_has_no_embeddings_and_says_so_before_sending(upstream: Upstream) -> None:
    with pytest.raises(CannotExpress, match="embeddings"):
        convert(upstream, KIND, Embed(("uno",)))

    assert upstream.requests == []


def test_its_models_are_listed_with_its_version_and_all_at_once(upstream: Upstream) -> None:
    request = list_models(PROFILES[KIND], f"{upstream.url}/v1", Secret(CREDENTIAL))

    assert request.url == f"{upstream.url}/v1/models?limit=1000"
    assert request.headers["anthropic-version"] == VERSION


def test_it_is_a_known_kind_with_its_address() -> None:
    profile = PROFILES[KIND]

    assert (profile.base_url, profile.needs_credential) == ("https://api.anthropic.com/v1", True)
