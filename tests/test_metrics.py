"""T5-03: métricas para Prometheus, sin contenido y solo con su token."""

import time
from pathlib import Path

import pytest
from serving import CREDENTIAL, PROMPT, Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat

from core.secret import Secret
from core.settings import ConfigurationError, load, read_metrics_token
from gateway.metrics import Metrics, Served, allowed

TOKEN = "t" * 40


def done(**changes: object) -> Served:
    found = {
        "kind": "chat",
        "alias": "asistente",
        "provider": "nube",
        "model": "modelo-real",
        "status": 200,
        "code": "",
        "seconds": 0.3,
        "first_seconds": None,
        "attempts": 1,
        "input_tokens": 10,
        "output_tokens": None,
    }
    return Served(**{**found, **changes})  # type: ignore[arg-type]


def test_counters_and_histograms_in_the_text_format() -> None:
    metrics = Metrics()
    metrics.http("/v1/chat/completions", 200)
    metrics.http(None, 404)
    metrics.served(done())
    metrics.served(done(status=429, code="rate_limited", seconds=200.0, attempts=0))
    text = metrics.render(pending=3)
    assert 'kronllm_http_requests_total{route="other",status="404"} 1' in text
    target = 'kind="chat",alias="asistente",provider="nube",model="modelo-real"'
    assert f'kronllm_requests_total{{{target},status="200",code=""}} 1' in text
    assert f'kronllm_requests_total{{{target},status="429",code="rate_limited"}} 1' in text
    assert f"kronllm_attempts_total{{{target}}} 1" in text
    # Los tokens que el proveedor no dijo no cuentan como cero.
    assert f'kronllm_tokens_total{{{target},direction="input"}} 20' in text
    assert 'direction="output"' not in text
    where = 'kind="chat",alias="asistente"'
    assert f'kronllm_request_duration_seconds_bucket{{{where},le="0.5"}} 1' in text
    assert f'kronllm_request_duration_seconds_bucket{{{where},le="+Inf"}} 2' in text
    assert f"kronllm_request_duration_seconds_count{{{where}}} 2" in text
    assert "kronllm_first_token_seconds_count" not in text
    assert text.endswith("kronllm_usage_pending 3\n")


def test_label_values_are_escaped() -> None:
    metrics = Metrics()
    metrics.served(done(alias='a"b\\c\nd'))
    assert 'alias="a\\"b\\\\c\\nd"' in metrics.render(0)


def test_only_the_configured_token_reads_them() -> None:
    assert not allowed(None)(f"Bearer {TOKEN}")
    may = allowed(Secret(TOKEN))
    assert may(f"Bearer {TOKEN}")
    for given in (None, "", TOKEN, f"Bearer {TOKEN}x", f"Basic {TOKEN}", "Bearer "):
        assert not may(given)


def test_the_token_is_read_from_its_file(tmp_path: Path) -> None:
    good = tmp_path / "token"
    good.write_text(TOKEN + "\n")
    assert read_metrics_token(good).reveal() == TOKEN
    for wrong in ("corto", "con espacio " + TOKEN, "ñ" * 40, "x" * 300):
        good.write_text(wrong)
        with pytest.raises(ConfigurationError, match="KRONLLM_METRICS_TOKEN_FILE"):
            read_metrics_token(good)
    with pytest.raises(ConfigurationError, match="no se puede leer"):
        read_metrics_token(tmp_path / "no-existe")
    environment = {"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_METRICS_TOKEN_FILE": "token"}
    with pytest.raises(ConfigurationError, match="ruta absoluta"):
        load(environment)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_without_a_token_there_are_no_metrics(serve: Serve) -> None:
    client = serve()
    answer = client.send("GET", "/metrics", Authorization=f"Bearer {TOKEN}")
    assert (answer.status, answer.error["code"]) == (404, "not_found")


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_metrics_need_their_token_and_say_nothing_private(serve: Serve, upstream: Upstream) -> None:
    client = serve(metrics_token=Secret(TOKEN))
    for given in ("", client.key, f"Bearer {client.key}", f"Bearer {TOKEN}x"):
        answer = client.send("GET", "/metrics", Authorization=given)
        assert (answer.status, answer.error["code"]) == (401, "invalid_metrics_token")
    upstream.always(chat())
    assert client.ask().status == 200
    text = ""
    for _ in range(50):
        answer = client.send("GET", "/metrics", Authorization=f"Bearer {TOKEN}")
        text = answer.body.decode()
        if "kronllm_requests_total{" in text:
            break
        time.sleep(0.05)
    assert answer.status == 200
    assert answer.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert answer.headers["cache-control"] == "no-store"
    assert 'alias="asistente",provider="nube",model="modelo-real",status="200"' in text
    assert 'kronllm_http_requests_total{route="/v1/chat/completions",status="200"} 1' in text
    for private in (client.key, client.key[:12], TOKEN, CREDENTIAL, PROMPT):
        assert private not in text
