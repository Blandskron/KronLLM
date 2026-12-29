"""T3-04: ritmo y concurrencia por clave y por destino."""

import threading
import time

import pytest
from serving import Client, Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat, slow

from access.keys import create_key
from access.services import AccessError
from catalog.services import save_alias
from routing.pace import BUSY_WAIT, Pace
from tenancy.models import Organization


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_rhythm_refills_and_lets_spend_what_was_saved() -> None:
    clock = Clock()
    pace = Pace(clock)
    assert [pace.admit("k", 2, None) for _ in range(3)] == [None, None, pytest.approx(30)]
    clock.now = 30
    assert pace.admit("k", 2, None) is None
    assert pace.admit("k", 2, None) == pytest.approx(30)
    clock.now = 1000  # no se ahorra más de un minuto
    assert [pace.admit("k", 2, None) for _ in range(3)][2] is not None


def test_at_once_counts_what_is_running() -> None:
    pace = Pace(Clock())
    assert pace.admit("k", None, 1) is None
    assert pace.admit("k", None, 1) == BUSY_WAIT
    assert pace.admit("otra", None, 1) is None
    pace.release("k", 1)
    assert pace.admit("k", None, 1) is None


def test_without_limits_nothing_is_counted() -> None:
    pace = Pace(Clock())
    assert all(pace.admit("k", None, None) is None for _ in range(1000))
    pace.release("k", None)


@pytest.mark.django_db
def test_a_limit_is_a_number_of_requests(mine: Organization) -> None:
    for wrong in (0, -1, 100_001):
        with pytest.raises(AccessError, match="de 1 a 100000"):
            create_key(mine, "app", per_minute=wrong)
    row, _ = create_key(mine, "app", per_minute=60, at_once=2)
    assert (row.per_minute, row.at_once) == (60, 2)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_key_over_its_rhythm_gets_a_429_that_says_when(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(chat())
    client = serve(per_minute=2)
    _, free_key = create_key(mine, "otra")
    free = Client(client.port, free_key.reveal())

    answers = [client.ask() for _ in range(3)]

    assert [answer.status for answer in answers] == [200, 200, 429]
    assert answers[2].error["code"] == "rate_limited"
    assert 1 <= int(answers[2].headers["retry-after"]) <= 30
    assert answers[2].headers.get("x-should-retry") != "false"
    assert free.ask().status == 200  # otra clave no lo nota
    assert len(upstream.requests) == 3


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_key_at_once_counts_until_the_answer_ends(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(slow(chat(), delay=0.6))
    client = serve(at_once=1)
    found: list[int] = []
    first = threading.Thread(target=lambda: found.append(client.ask().status))
    first.start()
    time.sleep(0.2)

    assert client.ask().error["code"] == "rate_limited"
    first.join()
    assert found == [200]
    assert client.ask().status == 200


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_destination_at_its_limit_sends_to_the_next(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    destinations = [
        {"provider": "nube", "model": "primero", "per_minute": 1},
        {"provider": "nube", "model": "segundo", "priority": 2, "at_once": 5},
    ]
    save_alias(mine, "doble", destinations=destinations)
    upstream.always(chat())
    client = serve()

    assert [client.ask("doble").status for _ in range(2)] == [200, 200]
    assert [request.json()["model"] for request in upstream.requests] == ["primero", "segundo"]


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_when_every_destination_is_at_its_limit_it_is_a_429(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    save_alias(mine, "lento", destinations=[{"provider": "nube", "model": "m", "per_minute": 1}])
    upstream.always(chat())
    client = serve()

    assert client.ask("lento").status == 200
    refused = client.ask("lento")
    assert (refused.status, refused.error["code"]) == (429, "rate_limited")
    assert len(upstream.requests) == 1
