"""El proveedor simulado hace lo que dice: las demás pruebas confían en él."""

import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPResponse, IncompleteRead

import pytest
from upstream import (
    Reply,
    Upstream,
    chat,
    chat_stream,
    cut_stream,
    endless_stream,
    error,
    rate_limited,
    redirect,
    slow,
)


@contextmanager
def post(upstream: Upstream, timeout: float = 5) -> Iterator[HTTPResponse]:
    address = upstream.url.removeprefix("http://")
    with closing(HTTPConnection(address, timeout=timeout)) as connection:
        connection.request("POST", "/v1/chat/completions", b'{"model": "m"}', {"X-Prueba": "1"})
        with connection.getresponse() as response:
            yield response


def test_answers_and_remembers_the_request(upstream: Upstream) -> None:
    upstream.reply(chat("Hola"))

    with post(upstream) as response:
        answer = json.load(response)

    assert answer["choices"][0]["message"]["content"] == "Hola"
    assert answer["usage"]["total_tokens"] == 9
    [request] = upstream.requests
    assert (request.method, request.path) == ("POST", "/v1/chat/completions")
    assert request.headers["x-prueba"] == "1"
    assert request.json() == {"model": "m"}


def test_streams_events_in_order(upstream: Upstream) -> None:
    upstream.reply(chat_stream("uno", "dos"))

    with post(upstream) as response:
        assert response.headers["Content-Type"] == "text/event-stream"
        events = response.read().decode().split("\n\n")[:-1]

    parsed = [json.loads(event.removeprefix("data: ")) for event in events[:-1]]
    texts = [part["choices"][0]["delta"].get("content") for part in parsed if part["choices"]]
    assert texts == ["uno", "dos", None]
    assert parsed[-1]["usage"]["completion_tokens"] == 2
    assert events[-1] == "data: [DONE]"


def test_replies_follow_the_order_and_then_the_default(upstream: Upstream) -> None:
    upstream.reply(rate_limited(3), error(503))
    upstream.always(chat())

    seen = []
    for _ in range(4):
        with post(upstream) as response:
            seen.append((response.status, response.headers["Retry-After"]))

    assert seen == [(429, "3"), (503, None), (200, None), (200, None)]


def test_an_unprepared_request_is_noticed(upstream: Upstream) -> None:
    with post(upstream) as response:
        assert response.status == 500
        assert json.load(response)["error"]["code"] == "sin_respuesta_preparada"


@pytest.mark.parametrize("reply", [cut_stream("uno"), Reply(body=b"{", cut=True)])
def test_cuts_after_a_success_status(upstream: Upstream, reply: Reply) -> None:
    upstream.reply(reply)

    with post(upstream) as response:
        assert response.status == 200
        with pytest.raises(IncompleteRead) as cut:
            response.read()

    assert cut.value.partial


def test_a_slow_answer_exceeds_the_timeout(upstream: Upstream) -> None:
    upstream.reply(slow(chat(), delay=5))

    with pytest.raises(TimeoutError), post(upstream, timeout=0.1):
        pass


def test_a_slow_stream_delivers_the_first_event_early(upstream: Upstream) -> None:
    upstream.reply(slow(chat_stream("uno", "dos"), pause=0.1))
    start = time.monotonic()

    with post(upstream) as response:
        first = response.readline()
        early = time.monotonic() - start
        response.read()

    assert b"uno" in first
    assert time.monotonic() - start >= early + 0.3


def test_an_endless_stream_stops_when_the_reader_leaves(upstream: Upstream) -> None:
    upstream.reply(endless_stream())

    with post(upstream) as response:
        assert len(response.read(1_000_000)) == 1_000_000
        assert not upstream.disconnected.is_set()

    assert upstream.disconnected.wait(5)


def test_redirects(upstream: Upstream) -> None:
    upstream.reply(redirect("http://169.254.169.254/"))

    with post(upstream) as response:
        assert response.status == 307
        assert response.headers["Location"] == "http://169.254.169.254/"


def test_simultaneous_requests_get_one_reply_each(upstream: Upstream) -> None:
    upstream.reply(*(chat(str(number)) for number in range(40)))

    def ask(_: int) -> str:
        with post(upstream) as response:
            return str(json.load(response)["choices"][0]["message"]["content"])

    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(ask, range(40)))

    assert sorted(map(int, answers)) == list(range(40))
    assert len(upstream.requests) == 40
