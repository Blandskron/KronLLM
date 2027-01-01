"""T3-05: peticiones repetidas con ``Idempotency-Key``."""

import asyncio
import threading
import time
from typing import Any

import pytest
from serving import Answer, Client, Serve, a_server, an_instance, question  # noqa: F401
from upstream import Upstream, chat, chat_stream, embeddings, error, slow

from access.keys import create_key
from gateway.idempotency import KEEP, MOST, Found, Idempotency, Kept, fingerprint
from tenancy.models import Organization


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


KEPT = Kept(200, ((b"content-type", b"application/json"),), b"{}")


def test_the_same_body_in_another_order_is_the_same_request() -> None:
    assert fingerprint({"a": 1, "b": [1, 2]}) == fingerprint({"b": [1, 2], "a": 1})
    assert fingerprint({"a": 1}) != fingerprint({"a": 2})


def test_a_kept_answer_is_given_until_it_expires() -> None:
    async def run() -> None:
        clock = Clock()
        kept = Idempotency(clock)
        found, entry = kept.begin("k", "x")
        assert found is Found.NEW
        assert kept.begin("k", "x")[0] is Found.RUNNING
        kept.finish("k", entry, KEPT)
        assert entry.done.is_set()
        assert kept.begin("k", "x")[0] is Found.DONE
        assert kept.begin("k", "otro")[0] is Found.CONFLICT
        clock.now = KEEP + 1
        assert kept.begin("k", "otro")[0] is Found.NEW

    asyncio.run(run())


@pytest.mark.parametrize("kept", [None, Kept(503, (), b""), Kept(429, (), b"")])
def test_what_can_be_tried_again_is_not_kept(kept: Kept | None) -> None:
    async def run() -> None:
        memory = Idempotency(Clock())
        _, entry = memory.begin("k", "x")
        memory.finish("k", entry, kept)
        assert entry.done.is_set()
        assert memory.begin("k", "x")[0] is Found.NEW

    asyncio.run(run())


def test_the_oldest_leave_first() -> None:
    async def run() -> None:
        memory = Idempotency(Clock())
        for number in range(MOST + 1):
            memory.finish(number, memory.begin(number, "x")[1], KEPT)
        assert memory.begin(0, "x")[0] is Found.NEW
        assert memory.begin(MOST, "x")[0] is Found.DONE

    asyncio.run(run())


def test_a_replay_says_so_and_keeps_the_length_right() -> None:
    replayed = Kept(200, ((b"content-length", b"999"), (b"x-a", b"1")), b"hola").response()
    assert (b"content-length", b"4") in replayed.raw_headers
    assert (b"content-length", b"999") not in replayed.raw_headers
    assert (b"idempotent-replayed", b"true") in replayed.raw_headers


database = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def ask(client: Client, key: str, **options: Any) -> Answer:
    return client.send("POST", "/v1/chat/completions", question(**options), Idempotency_Key=key)


@database
def test_a_repeated_request_is_answered_without_sending_it_again(
    serve: Serve, upstream: Upstream
) -> None:
    upstream.always(chat())
    client = serve()

    first, again = ask(client, "pedido-1"), ask(client, "pedido-1")

    assert (first.status, again.status) == (200, 200)
    assert again.body == first.body
    assert again.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in first.headers
    assert len(upstream.requests) == 1
    assert ask(client, "pedido-2").status == 200
    assert len(upstream.requests) == 2


@database
def test_the_same_key_with_another_body_is_a_422(serve: Serve, upstream: Upstream) -> None:
    upstream.always(chat())
    client = serve()
    ask(client, "pedido")

    refused = ask(client, "pedido", temperature=0.5)

    assert (refused.status, refused.error["code"]) == (422, "idempotency_key_reused")
    assert len(upstream.requests) == 1


@database
def test_requests_at_the_same_time_wait_for_the_first(serve: Serve, upstream: Upstream) -> None:
    upstream.always(slow(chat(), delay=0.5))
    client = serve()
    found: list[Answer] = []
    threads = [
        threading.Thread(target=lambda: found.append(ask(client, "a-la-vez"))) for _ in range(3)
    ]
    for thread in threads:
        thread.start()
        time.sleep(0.05)
    for thread in threads:
        thread.join()

    assert [answer.status for answer in found] == [200, 200, 200]
    assert len({answer.body for answer in found}) == 1
    assert len(upstream.requests) == 1


@database
def test_a_stream_is_replayed_whole(serve: Serve, upstream: Upstream) -> None:
    upstream.always(chat_stream("Hola", " mundo"))
    client = serve()

    first, again = ask(client, "s", stream=True), ask(client, "s", stream=True)

    assert again.events() == first.events()
    assert again.headers["content-type"].startswith("text/event-stream")
    assert len(upstream.requests) == 1


@database
def test_what_failed_before_spending_can_be_tried_again(serve: Serve, upstream: Upstream) -> None:
    upstream.reply(error(503, Retry_After="999"))
    upstream.always(chat())
    client = serve()

    assert ask(client, "otra-vez").status != 200
    assert ask(client, "otra-vez").status == 200
    assert "idempotent-replayed" not in ask(client, "x").headers


@database
def test_each_key_has_its_own(serve: Serve, mine: Organization, upstream: Upstream) -> None:
    upstream.always(chat())
    client = serve()
    _, other = create_key(mine, "otra")

    ask(client, "mismo")
    ask(Client(client.port, other.reveal()), "mismo")

    assert len(upstream.requests) == 2


@database
@pytest.mark.parametrize("wrong", ["", "con espacio", "x" * 256, "ñ"])
def test_a_key_is_visible_text(serve: Serve, upstream: Upstream, wrong: str) -> None:
    upstream.always(chat())

    refused = ask(serve(), wrong)

    assert (refused.status, refused.error["code"]) == (400, "invalid_request")
    assert upstream.requests == []


@database
def test_embeddings_are_repeated_too(serve: Serve, upstream: Upstream) -> None:
    upstream.always(embeddings([0.5]))
    client = serve()
    body = {"model": "asistente", "input": "uno"}

    for _ in range(2):
        answer = client.send("POST", "/v1/embeddings", body, Idempotency_Key="e")
        assert answer.status == 200

    assert len(upstream.requests) == 1
