"""La ficha de Docker Hub, sin red: dice lo mismo que las guías y no enseña el token."""

import io
import json
import re
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import update_dockerhub

ROOT = Path(__file__).parent.parent
TOKEN = "centinela-91bc"


@pytest.fixture
def signed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKERHUB_USERNAME", "ana")
    monkeypatch.setenv("DOCKERHUB_TOKEN", TOKEN)


def test_it_fits_and_needs_no_token_to_know(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCKERHUB_TOKEN", raising=False)

    assert update_dockerhub.main(["--check"], call=lambda *_: pytest.fail("sin red")) == 0
    assert update_dockerhub.main([], call=lambda *_: pytest.fail("sin red")) == 1


def test_the_page_stands_on_its_own() -> None:
    page = update_dockerhub.read()
    # Docker Hub no resuelve enlaces relativos.
    assert re.findall(r"\]\((?!https://)[^)]*\)", page) == []
    # Cómo ponerlo en marcha lo dice el manual, que se prueba en la CI: la ficha no lo repite.
    assert "docs/integrar.md#1-poner-en-marcha-kronllm" in page
    assert "```" not in page


@pytest.mark.usefixtures("signed")
def test_it_changes_only_the_texts() -> None:
    sent: list[tuple[str, str, dict[str, str], str]] = []

    def call(method: str, url: str, body: dict[str, str], token: str) -> dict[str, Any]:
        sent.append((method, url, body, token))
        return {"access_token": "corto"}

    assert update_dockerhub.main([], call=call) == 0
    assert [(m, u, t) for m, u, _, t in sent] == [
        ("POST", "https://hub.docker.com/v2/auth/token", ""),
        ("PATCH", "https://hub.docker.com/v2/repositories/blandskron/kronllm/", "corto"),
    ]
    assert set(sent[1][2]) == {"description", "full_description"}


@pytest.mark.usefixtures("signed")
def test_a_refusal_does_not_show_the_token(capsys: pytest.CaptureFixture[str]) -> None:
    def call(*_: object) -> dict[str, Any]:
        raise update_dockerhub.Refused("Docker Hub respondió 401.")

    assert update_dockerhub.main([], call=call) == 1
    output = capsys.readouterr()
    assert "401" in output.err
    assert TOKEN not in output.out + output.err


SESSION = "sesion-77aa"


def answers(monkeypatch: pytest.MonkeyPatch, code: int, body: bytes, at: str = "PATCH") -> None:
    """Docker Hub al otro lado de ``send``: abre la sesión y falla en ``at``."""

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        if request.get_method() == at:
            raise urllib.error.HTTPError(request.full_url, code, "", Message(), io.BytesIO(body))
        return io.BytesIO(json.dumps({"access_token": SESSION}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


@pytest.mark.usefixtures("signed")
@pytest.mark.parametrize(
    ("at", "code", "said", "expected"),
    [
        ("PATCH", 403, "insufficient scope", ["«insufficient scope»", "«Read, Write, Delete»"]),
        ("POST", 401, "incorrect credentials", ["caducado"]),
        ("PATCH", 503, "", ["más tarde"]),
    ],
)
def test_a_refusal_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    at: str,
    code: int,
    said: str,
    expected: list[str],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    # Aunque Docker Hub repitiera lo que recibe, o intentara dar órdenes a GitHub.
    echo = f"{said}\n::warning::x {SESSION if at == 'PATCH' else TOKEN}"
    answers(monkeypatch, code, json.dumps({"message": echo if said else ""}).encode(), at)

    assert update_dockerhub.main([]) == 1
    output = capsys.readouterr()
    assert str(code) in output.err
    for text in expected:
        assert text in output.err.replace(" ::warning::x ***", "")
    assert output.err.startswith("::error title=")
    assert output.err.count("\n") == 1
    assert ("Sesión abierta" in output.out) == (at == "PATCH")
    assert TOKEN not in output.out + output.err
    assert SESSION not in output.out + output.err


@pytest.mark.usefixtures("signed")
@pytest.mark.parametrize("body", [b"<html>", b"[]", b""])
def test_an_odd_answer_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], body: bytes
) -> None:
    answers(monkeypatch, 403, body)
    assert update_dockerhub.main([]) == 1
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: io.BytesIO(body))
    assert update_dockerhub.main([]) == 1

    def slow(*_: object, **__: object) -> io.BytesIO:
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", slow)
    assert update_dockerhub.main([]) == 1
    assert "Traceback" not in capsys.readouterr().err


def test_nothing_waits_for_the_page() -> None:
    """Si la ficha falla, las imágenes y las versiones salen igual."""
    flows = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / ".github/workflows").iterdir()}
    page = flows.pop("dockerhub.yml")
    name = re.search(r"^name: (.+)$", page, re.M)
    group = re.search(r"^  group: (.+)$", page, re.M)
    assert name
    assert group
    for text in flows.values():
        assert "update_dockerhub" not in text
        assert name[1] not in text
        # Compartir grupo pondría una en la cola de la otra.
        assert f"group: {group[1]}\n" not in text
    assert "publish_image" not in page
    assert "workflow_run" not in page
