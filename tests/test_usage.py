"""T1-09: tokens, latencia y resultado de cada petición, sin contenido (SECURITY.md, A-02 y A-10).

El servidor es el de verdad. **El proveedor es simulado.**
"""

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.db import OperationalError
from serving import CREDENTIAL, PROMPT, Answer, Serve, a_server, an_instance, question  # noqa: F401
from upstream import (
    Reply,
    Upstream,
    chat,
    chat_stream,
    cut_stream,
    embeddings,
    endless_stream,
    error,
    slow,
)

from access.keys import Caller, create_key
from catalog.services import save_alias, save_provider
from config import cli
from core.secret import Secret
from gateway import chat_completions
from protocol.model import Usage
from tenancy.models import Organization
from tenancy.services import default_project
from usage import recorder
from usage.models import RequestRecord
from usage.recorder import Ended, Recorder, Spent
from usage.services import By, UsageError, requests, totals

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
ANSWER = "respuesta-privada"
TOKENS = ("input", "cache_read", "cache_write", "output", "reasoning")


@pytest.fixture(autouse=True)
def soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder, "EVERY", 0.02)
    monkeypatch.setattr(recorder, "RETRY", 0.02)


def saved(mine: Organization, expected: int) -> list[RequestRecord]:
    deadline = time.monotonic() + 10
    while True:
        rows = list(requests(mine, 1))
        if len(rows) >= expected or time.monotonic() > deadline:
            assert len(rows) == expected
            return rows
        time.sleep(0.02)


def tokens(row: RequestRecord) -> tuple[int | None, ...]:
    return tuple(getattr(row, f"{name}_tokens") for name in TOKENS)


# --- Desde el servidor


def test_each_request_leaves_its_tokens_time_and_result(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.reply(
        slow(chat(ANSWER), delay=0.2),
        slow(chat_stream("uno", "dos"), pause=0.1),
        embeddings([0.5]),
        error(429, Retry_After="999"),
    )
    client = serve()
    embed = {"model": "local", "input": PROMPT}
    answers = [client.ask(), client.ask(stream=True)]
    answers += [client.send("POST", "/v1/embeddings", embed), client.ask()]

    rows = saved(mine, 4)

    assert [str(row) for row in rows] == [answer.headers["x-request-id"] for answer in answers]
    assert [(r.kind, r.alias, r.provider, r.model, r.stream, r.status, r.code) for r in rows] == [
        ("chat", "asistente", "nube", "modelo-real", False, 200, ""),
        ("chat", "asistente", "nube", "modelo-real", True, 200, ""),
        ("embeddings", "local", "casa", "llama", False, 200, ""),
        ("chat", "asistente", "nube", "modelo-real", False, 429, "provider_rate_limited"),
    ]
    assert [(row.input_tokens, row.output_tokens) for row in rows] == [
        *((7, 2), (7, 2), (7, 0)),
        (None, None),
    ]
    whole, stream, *_ = rows
    assert (whole.duration_ms >= 200, whole.first_ms) == (True, None)
    assert stream.first_ms is not None
    assert stream.first_ms < stream.duration_ms
    assert {str(row.api_key) for row in rows} == {client.key.rpartition("_")[0]}
    assert {row.project_id for row in rows} == {default_project(mine).pk}
    written = str([vars(row) for row in rows])
    for secret in (PROMPT, ANSWER, CREDENTIAL, client.key):
        assert secret not in written


def test_what_reaches_no_model_is_not_counted(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(chat())
    client = serve()
    client.send("GET", "/v1/models")
    client.send("POST", "/v1/chat/completions", question(), Authorization="")
    client.ask("otro")
    # El consumo no se acepta de quien pide.
    assert client.ask(usage={"prompt_tokens": 0}).status == 400
    assert client.ask().status == 200
    [row] = saved(mine, 1)
    assert row.input_tokens == 7


@pytest.mark.parametrize("streaming", [False, True])
def test_unknown_is_not_zero(
    serve: Serve, mine: Organization, upstream: Upstream, streaming: bool
) -> None:
    def told(usage: Any) -> Reply:
        whole = chat()
        body = json.loads(whole.body)
        if usage is None:
            del body["usage"]
        else:
            body["usage"] = usage
        return Reply(body=json.dumps(body).encode())

    client = serve()
    if streaming:
        upstream.reply(cut_stream("Media"))
        assert client.ask(stream=True).status == 200
        [row] = saved(mine, 1)
        assert (row.code, tokens(row)) == ("provider_interrupted", (None,) * 5)
    else:
        absurd = {"prompt_tokens": 10**30, "completion_tokens": 3}
        upstream.reply(told(None), told(absurd))
        assert [client.ask().status for _ in range(2)] == [200, 200]
        silent, wrong = saved(mine, 2)
        assert tokens(silent) == (None,) * 5
        assert (wrong.input_tokens, wrong.output_tokens) == (None, 3)
    [total] = totals(mine, 1)
    assert total.unknown == total.requests


def test_what_was_paid_counts_even_if_it_could_not_be_told(
    serve: Serve, mine: Organization, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(chat_completions, "build_response", fail)
    upstream.reply(chat())
    assert serve().ask().status == 500
    [row] = saved(mine, 1)
    assert (row.code, row.input_tokens, row.output_tokens) == ("internal_error", 7, 2)


def test_who_leaves_counts(serve: Serve, mine: Organization, upstream: Upstream) -> None:
    upstream.reply(slow(endless_stream(10), pause=0.02))
    connection = serve().open("POST", "/v1/chat/completions", question(stream=True))
    connection.getresponse().readline()
    connection.close()
    [row] = saved(mine, 1)
    assert (row.status, row.code, row.input_tokens) == (200, "client_closed", None)


def test_changing_an_alias_does_not_rewrite_the_past(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(chat())
    assert serve().ask().status == 200
    saved(mine, 1)
    save_alias(mine, "asistente", provider="casa", model="otro")
    [row] = requests(mine, 1)
    assert (row.provider, row.model) == ("nube", "modelo-real")


# --- Si la base falla


def test_without_database_it_waits_in_memory_until_it_is_full(
    serve: Serve, mine: Organization, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream.always(chat())
    real = recorder.store

    def down(_: object) -> None:
        raise OperationalError("servidor y usuario")

    monkeypatch.setattr(recorder, "store", down)
    monkeypatch.setattr(recorder, "CAPACITY", 2)
    client = serve()
    assert [client.ask().status for _ in range(2)] == [200, 200]

    deadline = time.monotonic() + 5
    while (refused := client.ask()).status == 200:
        assert time.monotonic() < deadline
    assert (refused.status, refused.error["code"]) == (503, "unavailable")
    embed = client.send("POST", "/v1/embeddings", {"model": "local", "input": "a"})
    assert embed.status == 503
    sent = len(upstream.requests)
    assert client.send("GET", "/v1/models").status == 200  # no gasta

    monkeypatch.setattr(recorder, "store", real)
    saved(mine, sent)
    assert client.ask().status == 200


def record(mine: Organization, **options: Any) -> tuple[Spent, Ended]:
    row, _ = create_key(mine, "app")
    caller = Caller(row.pk, mine.pk, row.project_id, str(row), None)
    spent = Spent(caller, "chat", "asistente", "nube", "m", usage=Usage(input=1, output=1))
    values = {"started_at": datetime.now(UTC), "status": 200, "code": "", "duration_ms": 10.0}
    return spent, Ended(uuid4(), first_ms=None, **{**values, **options})


def test_closing_saves_what_was_pending(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder, "EVERY", 60)
    monkeypatch.setattr(recorder, "BATCH", 2)
    writer = Recorder()
    writer.start()
    for _ in range(5):
        writer.add(*record(mine))
    started = time.monotonic()
    writer.close()
    assert time.monotonic() - started < 3
    assert len(saved(mine, 5)) == 5


def test_what_is_lost_when_closing_is_said(
    mine: Organization, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def down(_: object) -> None:
        raise OperationalError("servidor y usuario")

    monkeypatch.setattr(recorder, "store", down)
    writer = Recorder()
    writer.start()
    writer.add(*record(mine))
    time.sleep(0.2)
    writer.close()
    levels = [entry.levelno for entry in caplog.records]
    # Se avisa una vez, no en cada intento.
    assert levels == [logging.WARNING, logging.ERROR]
    assert "1 peticiones" in caplog.text
    assert "servidor" not in caplog.text


def test_an_impossible_row_does_not_take_the_others(
    mine: Organization, caplog: pytest.LogCaptureFixture
) -> None:
    writer = Recorder()
    good, ended = record(mine)
    writer.add(good, ended)
    writer.add(*record(mine, status=10**30))
    writer.add(*record(mine))
    writer.start()
    # La misma dos veces, como tras un corte que deja la duda: cuenta una.
    writer.add(good, ended)
    writer.close()
    assert len(saved(mine, 2)) == 2
    assert caplog.text.count("consumo perdido de una petición") == 1


# --- Consultar


@pytest.fixture
def some(mine: Organization) -> Organization:
    now = datetime.now(UTC)
    writer = Recorder()
    writer.start()
    spent, ended = record(mine, duration_ms=100.0)
    spent.usage = Usage(input=10, output=4, reasoning=3)
    writer.add(spent, ended)
    failed, ended = record(mine, duration_ms=201.0, status=502, code="provider_interrupted")
    failed.usage = Usage()
    writer.add(failed, ended)
    other, ended = record(mine, duration_ms=5.0)
    other.alias, other.provider = "local", "casa"
    writer.add(other, ended)
    writer.add(*record(mine, started_at=now - timedelta(days=5)))
    writer.close()
    return mine


def test_totals(some: Organization) -> None:
    found = [
        (t.name, t.requests, t.failed, t.unknown, t.input_tokens, t.output_tokens, t.average_ms)
        for t in totals(some, 1)
    ]
    assert found == [("asistente", 2, 1, 1, 10, 4, 150), ("local", 1, 0, 0, 1, 1, 5)]
    assert [total.requests for total in totals(some, 6)] == [3, 1]
    assert [total.name for total in totals(some, 1, By.PROVIDER)] == ["casa m", "nube m"]
    keys = {str(row.api_key) for row in requests(some, 1)}
    assert {total.name for total in totals(some, 1, By.KEY)} == keys


def test_another_organization_sees_nothing(some: Organization) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    assert totals(other, 30) == []
    assert list(requests(other, 30)) == []


@pytest.mark.parametrize("days", [0, -1, 3651, 10**12])
def test_impossible_days_are_explained(mine: Organization, days: int) -> None:
    with pytest.raises(UsageError, match="3650"):
        totals(mine, days)


type Order = Callable[..., tuple[int, str, str]]


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Order:
    monkeypatch.setattr("os.umask", lambda _: 0)

    def run(*arguments: str) -> tuple[int, str, str]:
        code = cli.main(["usage", *arguments])
        return code, *capsys.readouterr()

    return run


def test_the_order(order: Order, some: Organization) -> None:
    code, output, _ = order("--days", "1")
    assert code == 0
    titles, *lines = output.splitlines()
    assert titles.split()[:3] == ["alias", "peticiones", "fallidas"]
    assert [line.split() for line in lines] == [
        ["asistente", "2", "1", "10", "4", "1", "150", "0", "-"],
        ["local", "1", "0", "1", "1", "0", "5", "0", "-"],
    ]
    assert len({len(line) for line in (titles, *lines)}) == 1

    found = json.loads(order("--json", "--by", "provider")[1])
    assert (found["days"], found["by"]) == (30, "provider")
    assert [total["requests"] for total in found["totals"]] == [1, 3]

    each = [json.loads(line) for line in order("--each", "--days", "1")[1].splitlines()]
    assert [(row["alias"], row["code"]) for row in each] == [
        ("asistente", ""),
        ("asistente", "provider_interrupted"),
        ("local", ""),
    ]
    assert (each[0]["reasoning_tokens"], each[1]["input_tokens"]) == (3, None)
    assert each[0]["key"].startswith("kllm_")


def test_the_order_without_requests(order: Order, mine: Organization) -> None:
    code, output, notice = order()
    assert (code, output, "No hay peticiones" in notice) == (0, "", True)
    assert json.loads(order("--json")[1])["totals"] == []
    assert order("--each")[:2] == (0, "")
    assert order("--days", "0")[0] == 1


def test_anthropic_cache_is_counted_from_the_server(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    """T2-06: Anthropic da la caché aparte de «input_tokens»; aquí se suma y se guarda."""
    save_provider(
        mine, "claude", "anthropic", base_url=f"{upstream.url}/v1", credential=Secret(CREDENTIAL)
    )
    save_alias(mine, "claude", provider="claude", model="claude-real")
    usage = {
        "input_tokens": 5,
        "cache_read_input_tokens": 3,
        "cache_creation_input_tokens": 2,
        "output_tokens": 4,
    }
    content = [{"type": "text", "text": "Hola"}]
    body: dict[str, Any] = {"id": "msg_1", "type": "message", "role": "assistant"}
    body["model"] = "claude-real"
    body |= {"content": content, "stop_reason": "end_turn", "usage": usage}
    upstream.reply(Reply(body=json.dumps(body).encode()))

    answer = serve().ask("claude")

    assert answer.status == 200
    sent = answer.json()
    assert sent["choices"][0]["message"]["content"] == "Hola"
    assert sent["usage"]["prompt_tokens"] == 10
    assert sent["usage"]["prompt_tokens_details"]["cached_tokens"] == 3
    [row] = saved(mine, 1)
    assert tokens(row) == (10, 3, 2, 4, None)
    assert (row.provider, row.model) == ("claude", "claude-real")
