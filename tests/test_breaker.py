"""T3-03: cortes por destino (docs/arquitectura.md#cortes)."""

from typing import Any

import pytest
from serving import Client, Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat, error

from access.keys import create_key
from catalog.services import save_alias
from protocol.model import JsonFormat, Refusal, Response, Stop, Text, ToolCall
from routing.breaker import PAUSE, THRESHOLD, Breakers, Health, useful
from tenancy.models import Organization

A, B, KEY, OTHER = "a", "b", "clave", "otra"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def fail(breakers: Breakers, times: int, *keys: str, health: Health = Health.AVAILABILITY) -> None:
    for n in range(times):
        breakers.failed(A, keys[n % len(keys)], health)


def test_failures_of_several_keys_cut_for_everyone(clock: Clock) -> None:
    breakers = Breakers(clock)
    fail(breakers, THRESHOLD - 1, KEY, OTHER)
    assert breakers.closed_for(A, KEY)
    fail(breakers, 1, KEY)
    assert not breakers.closed_for(A, KEY)
    assert not breakers.closed_for(A, "una tercera")
    assert breakers.closed_for(B, KEY)  # otro destino sigue
    assert breakers.wait(A, KEY) == pytest.approx(PAUSE)


def test_one_key_alone_only_cuts_itself(clock: Clock) -> None:
    breakers = Breakers(clock)
    fail(breakers, THRESHOLD, KEY)
    assert not breakers.closed_for(A, KEY)
    assert breakers.closed_for(A, OTHER)


def test_after_the_pause_one_probe_decides(clock: Clock) -> None:
    breakers = Breakers(clock)
    fail(breakers, THRESHOLD, KEY, OTHER)
    clock.now += PAUSE
    assert breakers.closed_for(A, KEY)  # la prueba
    assert not breakers.closed_for(A, OTHER)  # solo una a la vez
    breakers.failed(A, KEY, Health.AVAILABILITY)
    assert not breakers.closed_for(A, OTHER)  # falló: otra pausa, para todos
    clock.now += PAUSE
    assert breakers.closed_for(A, OTHER)
    breakers.succeeded(A, OTHER, Health.AVAILABILITY)
    assert breakers.closed_for(A, KEY)
    assert breakers.closed_for(A, OTHER)


def test_a_probe_that_never_answers_lets_another_through(clock: Clock) -> None:
    breakers = Breakers(clock)
    fail(breakers, THRESHOLD, KEY, OTHER)
    clock.now += PAUSE
    assert breakers.closed_for(A, KEY)
    clock.now += PAUSE
    assert breakers.closed_for(A, OTHER)


def test_the_two_classes_are_counted_apart(clock: Clock) -> None:
    breakers = Breakers(clock)
    fail(breakers, THRESHOLD - 1, KEY, OTHER)
    fail(breakers, THRESHOLD - 1, KEY, OTHER, health=Health.QUALITY)
    breakers.succeeded(A, KEY, Health.QUALITY)
    assert breakers.closed_for(A, KEY)
    fail(breakers, 1, KEY)
    assert not breakers.closed_for(A, KEY)


def test_a_success_starts_the_count_again(clock: Clock) -> None:
    breakers = Breakers(clock)
    fail(breakers, THRESHOLD - 1, KEY, OTHER)
    breakers.succeeded(A, KEY, Health.AVAILABILITY)
    fail(breakers, THRESHOLD - 1, KEY, OTHER)
    assert breakers.closed_for(A, KEY)


def answer(*content: Any, stop: Stop = Stop.END) -> Response:
    return Response("1", "m", tuple(content), stop)


SCHEMA = JsonFormat({"type": "object", "required": ["zona"]}, "tiempo")


@pytest.mark.parametrize(
    ("response", "wanted", "expected"),
    [
        (answer(Text("Hola")), None, True),
        (answer(), None, False),
        (answer(Text("  ")), None, False),
        (answer(Text("Hola"), stop=Stop.FAILED), None, False),
        # No cuentan: un final por longitud, un rechazo, una llamada a una herramienta.
        (answer(stop=Stop.LENGTH), None, True),
        (answer(Refusal("No")), None, True),
        (answer(ToolCall("1", "f", "{}")), SCHEMA, True),
        (answer(Text('{"zona": "Santiago"}')), SCHEMA, True),
        (answer(Text('{"otra": 1}')), SCHEMA, False),
        (answer(Text("[1]")), JsonFormat(), False),
        (answer(Text("no es JSON")), JsonFormat(), False),
    ],
)
def test_what_counts_as_a_useless_answer(
    response: Response, wanted: JsonFormat | None, expected: bool
) -> None:
    assert useful(response, wanted) is expected


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_cut_destination_is_skipped_and_then_tried_again(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    """En el servidor: fallos de dos claves cortan el primer destino, y lo siguiente va al otro."""
    destinations = [
        {"provider": "nube", "model": "primero"},
        {"provider": "casa", "model": "segundo", "priority": 2},
    ]
    save_alias(mine, "doble", destinations=destinations)
    # El mismo destino, por otro alias: los fallos cuentan por destino, no por alias.
    save_alias(mine, "solo", provider="nube", model="primero")
    client = serve()
    _, other_key = create_key(mine, "otra")
    other = Client(client.port, other_key.reveal())

    upstream.always(error(500))
    for n in range(THRESHOLD):
        (client if n % 2 else other).ask("solo")
    upstream.requests.clear()
    upstream.always(chat())

    assert client.ask("doble").status == 200
    assert [request.json()["model"] for request in upstream.requests] == ["segundo"]


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_when_every_destination_is_cut_it_says_when_to_come_back(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    client = serve()
    _, other_key = create_key(mine, "otra")
    other = Client(client.port, other_key.reveal())
    upstream.always(error(500))
    for n in range(THRESHOLD):
        (client if n % 2 else other).ask()
    sent = len(upstream.requests)

    refused = client.ask()

    assert (refused.status, refused.error["code"]) == (503, "provider_paused")
    assert 1 <= int(refused.headers["retry-after"]) <= PAUSE
    assert len(upstream.requests) == sent
    assert refused.headers.get("x-should-retry") != "false"


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_one_key_cannot_cut_the_destination_for_another(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    client = serve()
    _, other_key = create_key(mine, "otra")
    other = Client(client.port, other_key.reveal())
    upstream.always(error(500))
    for _ in range(THRESHOLD):
        client.ask()

    assert client.ask().error["code"] == "provider_paused"
    upstream.always(chat())
    assert other.ask().status == 200
