"""T5-02: ritmo, concurrencia y cortes compartidos en Valkey, y una sola réplica sin él.

Usa un ``redis-server`` (o ``valkey-server``) real en un puerto local, o el de
``KRONLLM_TEST_VALKEY_URL``. Sin ninguno, estas pruebas se omiten; la CI siempre tiene uno.
"""

import asyncio
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest
from serving import Serve, a_server, an_instance, question  # noqa: F401
from upstream import Upstream, chat

from core.secret import Secret
from core.settings import ConfigurationError, load
from core.valkey import PREFIX, Valkey
from gateway.replica import ALONE, Sole
from routing.breaker import Health
from routing.pace import BUSY_WAIT
from routing.shared import Distributed, Unavailable

KEY_A, KEY_B = "clave-a", "clave-b"
WHERE = ("org", "nube", "modelo-real")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def valkey_url() -> Iterator[str]:
    if given := os.environ.get("KRONLLM_TEST_VALKEY_URL"):
        yield given
        return
    binary = shutil.which("valkey-server") or shutil.which("redis-server")
    if binary is None:
        pytest.skip("sin valkey-server ni redis-server")
    port = _free_port()
    process = subprocess.Popen(
        [binary, "--port", str(port), "--save", "", "--appendonly", "no", "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        process.terminate()
        process.wait(10)


def _run[T](work: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(work)


async def _flushed(url: str) -> Valkey:
    valkey = Valkey(Secret(url))
    await valkey._client.flushdb()
    return valkey


async def _flush(url: str) -> None:
    await (await _flushed(url)).aclose()


def test_the_rate_is_shared(valkey_url: str) -> None:
    async def work() -> None:
        one, two = await _flushed(valkey_url), Valkey(Secret(valkey_url))
        first, second = Distributed(one, lease=60), Distributed(two, lease=60)
        assert await first.admit(KEY_A, 2, None, "h1") is None
        assert await second.admit(KEY_A, 2, None, "h2") is None
        wait = await first.admit(KEY_A, 2, None, "h3")
        assert wait is not None
        assert 0 < wait <= 30
        # Otra clave tiene su propio cubo.
        assert await second.admit(KEY_B, 2, None, "h4") is None
        await first.aclose()
        await second.aclose()

    _run(work())


def test_concurrency_is_shared_and_frees_itself(valkey_url: str) -> None:
    async def work() -> None:
        one, two = await _flushed(valkey_url), Valkey(Secret(valkey_url))
        first, second = Distributed(one, lease=0.3), Distributed(two, lease=0.3)
        assert await first.admit(KEY_A, None, 1, "h1") is None
        assert await second.admit(KEY_A, None, 1, "h2") == BUSY_WAIT
        await first.release(KEY_A, 1, "h1")
        assert await second.admit(KEY_A, None, 1, "h2") is None
        # Una réplica que muere sin liberar: el hueco caduca solo.
        await asyncio.sleep(0.4)
        assert await first.admit(KEY_A, None, 1, "h3") is None
        await first.aclose()
        await second.aclose()

    _run(work())


def test_cuts_are_shared_and_one_key_cuts_only_itself(valkey_url: str) -> None:
    async def work() -> None:
        one, two = await _flushed(valkey_url), Valkey(Secret(valkey_url))
        first, second = Distributed(one, lease=60), Distributed(two, lease=60)
        for _ in range(5):
            await first.failed(WHERE, KEY_A, Health.AVAILABILITY)
        assert not await second.closed_for(WHERE, KEY_A)
        assert await second.closed_for(WHERE, KEY_B)
        assert 0 < await second.wait(WHERE, KEY_A) <= 30
        await second.succeeded(WHERE, KEY_A, Health.AVAILABILITY)
        assert await first.closed_for(WHERE, KEY_A)
        for number in range(5):
            await (first if number % 2 else second).failed(
                WHERE, KEY_A if number % 2 else KEY_B, Health.QUALITY
            )
        assert not await first.closed_for(WHERE, KEY_A)
        assert not await second.closed_for(WHERE, KEY_B)
        await first.aclose()
        await second.aclose()

    _run(work())


def test_after_the_pause_a_single_probe_goes_through(valkey_url: str) -> None:
    async def work() -> None:
        valkey = await _flushed(valkey_url)
        for number in range(5):
            await valkey.failed(WHERE, KEY_A if number % 2 else KEY_B, "availability", 5, 0.2)
        assert not await valkey.closed_for(WHERE, KEY_B, 0.2)
        await asyncio.sleep(0.25)
        assert await valkey.closed_for(WHERE, KEY_B, 0.2)  # la prueba
        assert not await valkey.closed_for(WHERE, KEY_A, 0.2)  # solo una
        # La prueba falla: otra pausa, de todos otra vez.
        await valkey.failed(WHERE, KEY_B, "availability", 5, 0.2)
        assert not await valkey.closed_for(WHERE, KEY_A, 0.2)
        await valkey.aclose()

    _run(work())


def test_nothing_readable_is_stored(valkey_url: str) -> None:
    async def work() -> list[str]:
        valkey = await _flushed(valkey_url)
        await valkey.admit(KEY_A, 5, 5, "h1", 60, 1.0)
        await valkey.failed(WHERE, KEY_A, "availability", 5, 30)
        keys = [key async for key in valkey._client.scan_iter("*")]
        values = [str(await valkey._client.hgetall(key)) for key in keys if "breaker" in key]  # type: ignore[misc]
        await valkey.aclose()
        return keys + values

    found = _run(work())
    assert found
    assert all(key.startswith(PREFIX) for key in found if not key.startswith("{"))
    for private in (KEY_A, "org", "nube", "modelo-real"):
        assert all(private not in item for item in found)


def test_without_valkey_the_rate_does_not_let_anything_through() -> None:
    async def work() -> None:
        shared = Distributed(Valkey(Secret(f"redis://127.0.0.1:{_free_port()}/0")), lease=60)
        with pytest.raises(Unavailable):
            await shared.admit(KEY_A, 5, None, "h1")
        assert await shared.admit(KEY_A, None, None, "h1") is None  # sin límites, no pregunta
        assert await shared.closed_for(WHERE, KEY_A)  # los cortes dejan pasar
        await shared.failed(WHERE, KEY_A, Health.AVAILABILITY)
        await shared.release(KEY_A, 1, "h1")
        await shared.aclose()

    _run(work())


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_two_replicas_share_the_rate_of_a_key(
    serve: Serve, upstream: Upstream, valkey_url: str
) -> None:
    _run(_flush(valkey_url))
    upstream.always(chat())
    first = serve(shared=Distributed(Valkey(Secret(valkey_url)), lease=60), per_minute=1)
    second = serve(shared=Distributed(Valkey(Secret(valkey_url)), lease=60), key=first.key)
    assert first.ask().status == 200
    answer = second.ask()
    assert (answer.status, answer.error["code"]) == (429, "rate_limited")
    assert int(answer.headers["retry-after"]) > 0


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_key_with_limits_gets_503_if_valkey_is_down(serve: Serve, upstream: Upstream) -> None:
    upstream.always(chat())
    down = Distributed(Valkey(Secret(f"redis://127.0.0.1:{_free_port()}/0")), lease=60)
    limited = serve(shared=down, per_minute=10)
    answer = limited.ask()
    assert (answer.status, answer.error["code"]) == (503, "unavailable")
    free = serve(
        shared=Distributed(Valkey(Secret(f"redis://127.0.0.1:{_free_port()}/0")), lease=60)
    )
    assert free.ask().status == 200
    assert len(upstream.requests) == 1


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_without_valkey_a_second_replica_does_not_start() -> None:
    first, second, again = Sole(8070), Sole(8071), Sole(8070)
    assert first.take(patience=0)
    try:
        assert not second.take(patience=0)
        # El mismo equipo y puerto, tras reiniciarse, la vuelve a tomar.
        assert again.take(patience=0)
        again.close()
    finally:
        first.close()
    assert second.take(patience=0)
    second.close()
    assert "KRONLLM_VALKEY_URL" in ALONE


@pytest.mark.parametrize(
    "value",
    ["valkey:6379", "http://x:6379", "redis://:clave123@x:99999", "redis://x/base", "redis://"],
)
def test_the_valkey_address_is_checked_without_repeating_it(tmp_path: Path, value: str) -> None:
    environment = {"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_VALKEY_URL": value}
    with pytest.raises(ConfigurationError, match="KRONLLM_VALKEY_URL") as caught:
        load(environment)
    assert "clave123" not in str(caught.value)
    good = {**environment, "KRONLLM_VALKEY_URL": "rediss://:clave123@valkey:6380/1"}
    found = load(good).valkey_url
    assert found is not None
    assert found.reveal() == "rediss://:clave123@valkey:6380/1"
    assert "clave123" not in repr(load(good))
