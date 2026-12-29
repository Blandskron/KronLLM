"""T3-02: reintentos y fallback, una prueba por fila de docs/arquitectura.md#qué-se-reintenta.

El proveedor es simulado. Los destinos de un alias van al mismo simulador con modelos distintos, así
que el modelo de cada petición dice adónde fue.
"""

import logging
import time
from dataclasses import replace
from typing import Any

import pytest
from serving import CREDENTIAL, Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat, chat_stream, cut_stream, error

from catalog.services import save_alias, save_provider
from core.settings import load
from gateway.app import Limits
from protocol.failure import Kind
from routing.retry import MOST_RETRIES, RULES, Tally, next_step, wait
from tenancy.models import Organization
from usage.models import RequestRecord

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


# --- Las reglas, solas


def step(kind: Kind, tally: Tally, **options: bool) -> str | None:
    found = {"more_destinations": True, "uncertain_allowed": False, "can_wait": True}
    return next_step(kind, tally, **(found | options))


@pytest.mark.parametrize(
    ("kind", "first", "then"),
    [
        (Kind.NOT_CONNECTED, "same", "other"),
        (Kind.RATE_LIMITED, "same", "other"),
        (Kind.OVERLOADED, "same", "other"),
        (Kind.BLOCKED, "other", "other"),
        (Kind.QUOTA, "other", "other"),
        (Kind.CREDENTIAL, "other", "other"),
        (Kind.NOT_FOUND, "other", "other"),
        (Kind.SERVER, "other", None),
        (Kind.UNCERTAIN, None, None),
        (Kind.REJECTED, None, None),
        (Kind.FORMAT, None, None),
    ],
)
def test_each_failure_has_its_rule(kind: Kind, first: str | None, then: str | None) -> None:
    tally = Tally()
    assert (step(kind, tally), step(kind, tally)) == (first, then)
    # Nunca más de dos.
    assert step(kind, tally) is None
    assert tally.retries <= MOST_RETRIES


def test_with_one_destination_only_the_same_can_be_repeated() -> None:
    tally = Tally()
    found = [step(Kind.OVERLOADED, tally, more_destinations=False) for _ in range(3)]
    assert found == ["same", "same", None]
    assert step(Kind.CREDENTIAL, Tally(), more_destinations=False) is None


def test_what_could_have_been_charged_goes_elsewhere_only_if_the_alias_says() -> None:
    assert step(Kind.UNCERTAIN, Tally(), uncertain_allowed=True) == "other"
    # Pero nunca al mismo sitio: pagaría dos veces.
    assert step(Kind.UNCERTAIN, Tally(), uncertain_allowed=True, more_destinations=False) is None


def test_a_wait_that_does_not_fit_goes_elsewhere() -> None:
    assert step(Kind.RATE_LIMITED, Tally(), can_wait=False) == "other"
    assert step(Kind.RATE_LIMITED, Tally(), can_wait=False, more_destinations=False) is None


def test_the_wait_grows_and_retry_after_rules() -> None:
    assert wait(1, None, 10, lambda: 0.999) == pytest.approx(0.4995)
    assert wait(2, None, 10, lambda: 0.999) == pytest.approx(0.999)
    assert wait(9, None, 100, lambda: 0.999) == pytest.approx(7.992)  # 8 s como mucho
    assert wait(1, 3, 10) == 3
    assert wait(1, 3, 2) is None
    assert RULES.keys() == set(Kind)


# --- En el servidor


def two(mine: Organization, **options: Any) -> None:
    """Un alias con dos destinos del mismo proveedor: «primero» y, si falla, «segundo»."""
    destinations = [
        {"provider": "nube", "model": "primero"},
        {"provider": "nube", "model": "segundo", "priority": 2},
    ]
    save_alias(mine, "doble", destinations=destinations, **options)


def models(upstream: Upstream) -> list[str]:
    return [request.json()["model"] for request in upstream.requests]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        # 429 que pide esperar más que el plazo: al otro, sin esperar.
        (error(429, "rate_limit_exceeded", Retry_After="999"), ["primero", "segundo"]),
        # 503 sin espera dicha: una vez en el mismo y después al otro.
        (error(503), ["primero", "primero", "segundo"]),
        # Esperar no lo arregla: al otro.
        (error(429, "insufficient_quota"), ["primero", "segundo"]),
        (error(401), ["primero", "segundo"]),
        (error(404, "model_not_found"), ["primero", "segundo"]),
        # Respondió con un error: al otro.
        (error(500), ["primero", "segundo"]),
    ],
)
def test_what_was_not_charged_goes_to_the_next_destination(
    serve: Serve, mine: Organization, upstream: Upstream, failure: Any, expected: Any, stream: bool
) -> None:
    two(mine)
    upstream.reply(*[failure] * (len(expected) - 1), chat_stream() if stream else chat())

    answer = serve().ask("doble", stream=stream)

    assert answer.status == 200
    assert models(upstream) == expected


def test_a_server_error_changes_destination_only_once(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    destinations = [{"provider": "nube", "model": f"m{n}", "priority": n} for n in (1, 2, 3)]
    save_alias(mine, "triple", destinations=destinations)
    upstream.always(error(500))

    answer = serve().ask("triple")

    assert (answer.status, answer.error["code"]) == (502, "provider_failed")
    assert models(upstream) == ["m1", "m2"]
    assert answer.headers["x-should-retry"] == "false"


def test_never_more_than_two_retries_and_each_attempt_counts(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    destinations = [{"provider": "nube", "model": f"m{n}", "priority": n} for n in (1, 2, 3, 4)]
    save_alias(mine, "cuadruple", destinations=destinations)
    upstream.always(error(401))

    answer = serve().ask("cuadruple")

    assert (answer.status, answer.error["code"]) == (502, "provider_credential")
    assert models(upstream) == ["m1", "m2", "m3"]
    row = saved_row(mine)
    assert (row.attempts, row.provider, row.model) == (3, "nube", "m3")


@pytest.mark.parametrize("allowed", [False, True])
def test_what_could_have_been_charged_moves_only_if_the_alias_allows(
    serve: Serve, mine: Organization, upstream: Upstream, allowed: bool
) -> None:
    two(mine, retry_uncertain=allowed)
    upstream.reply(error(504), chat())

    answer = serve().ask("doble")

    assert answer.status == (200 if allowed else 502)
    assert models(upstream) == (["primero", "segundo"] if allowed else ["primero"])


def test_a_rejected_request_is_not_repeated_anywhere(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    two(mine)
    upstream.always(error(400, "context_length_exceeded"))

    answer = serve().ask("doble")

    assert (answer.status, answer.error["code"]) == (400, "provider_rejected")
    assert models(upstream) == ["primero"]


def test_nothing_changes_once_content_reached_the_application(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    two(mine, retry_uncertain=True)
    upstream.reply(cut_stream("Media"), chat_stream())

    answer = serve().ask("doble", stream=True)

    assert answer.status == 200
    assert b"provider_interrupted" in answer.body
    assert models(upstream) == ["primero"]


def test_a_provider_that_does_not_answer_is_left_behind(
    serve: Serve, mine: Organization, upstream: Upstream, settings: Any
) -> None:
    """No se llegó a conectar: una vez más en el mismo, y después el siguiente."""
    allowed = f"127.0.0.1:1,127.0.0.1:{upstream.port}"
    data = str(settings.KRONLLM.data_dir)
    settings.KRONLLM = load({"KRONLLM_DATA_DIR": data, "KRONLLM_PRIVATE_PROVIDERS": allowed})
    save_provider(mine, "apagado", "openai-compatible", base_url="http://127.0.0.1:1/v1")
    destinations = [
        {"provider": "apagado", "model": "m"},
        {"provider": "nube", "model": "segundo", "priority": 2},
    ]
    save_alias(mine, "doble", destinations=destinations)
    upstream.reply(chat())

    answer = serve(replace(Limits(), connect=1)).ask("doble")

    assert answer.status == 200
    assert models(upstream) == ["segundo"]
    assert saved_row(mine).attempts == 3


def test_what_only_an_administrator_can_fix_is_told(
    serve: Serve, mine: Organization, upstream: Upstream, caplog: pytest.LogCaptureFixture
) -> None:
    two(mine)
    upstream.reply(error(401), chat())

    with caplog.at_level(logging.WARNING, "kronllm.provider"):
        assert serve().ask("doble").status == 200

    (said,) = [record for record in caplog.records if record.name == "kronllm.provider"]
    assert "credential" in said.getMessage()
    assert CREDENTIAL not in said.getMessage()


def test_every_attempt_fits_in_the_time_of_the_request(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    """Un 429 que pide más de lo que queda no se espera, ni siquiera con un solo destino."""
    upstream.always(error(429, "rate_limit_exceeded", Retry_After="2"))

    began = time.monotonic()
    answer = serve(replace(Limits(), total=1)).ask("asistente")

    assert (answer.status, answer.error["code"]) == (429, "provider_rate_limited")
    assert time.monotonic() - began < 1
    assert len(upstream.requests) == 1


def saved_row(mine: Organization) -> RequestRecord:
    deadline = time.monotonic() + 10
    while not (rows := list(RequestRecord.objects.in_organization(mine))):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    (row,) = rows
    return row


def test_each_attempt_is_counted(serve: Serve, mine: Organization, upstream: Upstream) -> None:
    two(mine)
    upstream.reply(error(500), chat())

    assert serve().ask("doble").status == 200
    row = saved_row(mine)
    assert (row.attempts, row.model, row.status) == (2, "segundo", 200)
