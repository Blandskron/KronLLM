"""T1-12: el formato de los registros (SECURITY.md, A-02). Lo que anota cada petición va en
``test_server``.
"""

import json
import logging
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from core import logs
from core.logs import Facts, JsonFormatter, facts, note

SECRET = "sk-Semilla-Que-No-Debe-Salir"


def written(name: str, message: object, *arguments: object, error: bool = False) -> dict[str, Any]:
    trace = sys.exc_info() if error else None
    record = logging.LogRecord(name, logging.ERROR, "sitio.py", 7, message, arguments, trace)
    line = JsonFormatter().format(record)
    assert line.isascii()
    assert "\n" not in line
    assert SECRET not in line
    entry: dict[str, Any] = json.loads(line)
    return entry


def test_what_another_library_says_is_not_repeated() -> None:
    """``asyncio`` cita los argumentos de lo que falla; otras, la petición entera."""
    entry = written("asyncio", f"Exception in callback f('{SECRET}')")
    assert (entry["logger"], entry["level"]) == ("asyncio", "ERROR")
    assert entry["message"].endswith("sitio.py:7")
    written("django.db.backends", "%s", SECRET)
    # Que se llame parecido no basta.
    written("kronllmx", SECRET)
    written("uvicorn.error", f"Exception in ASGI application\n{SECRET}")


def test_an_error_leaves_its_type_and_place_but_not_its_message() -> None:
    try:
        raise ValueError(SECRET)
    except ValueError:
        entry = written("uvicorn.error", "Exception in ASGI application\n", error=True)
    assert entry["message"] == "Exception in ASGI application"
    assert entry["error"].startswith("ValueError en ")
    assert "test_logs.py:" in entry["error"]


def test_facts_are_a_closed_list() -> None:
    note(code="nada")  # fuera de una petición no hay dónde
    token = facts.set(Facts("a" * 32))
    try:
        note(code="not_found")
        with pytest.raises(AttributeError):
            note(prompt=SECRET)
        entry = written("kronllm", "hola %s", "mundo")
    finally:
        facts.reset(token)
    assert (entry["message"], entry["request_id"]) == ("hola mundo", "a" * 32)
    assert entry["code"] == "not_found"
    assert "alias" not in entry


@pytest.fixture
def restored() -> Iterator[None]:
    names = (None, "kronllm", "django", "django.server")
    before = [
        (other, other.handlers[:], other.level, other.propagate)
        for other in map(logging.getLogger, names)
    ]
    yield
    for other, handlers, level, propagate in before:
        other.handlers[:], other.level, other.propagate = handlers, level, propagate
        other.setLevel(level)
    logging.raiseExceptions = True


@pytest.mark.usefixtures("restored")
def test_everything_goes_to_the_output_as_json(capsys: pytest.CaptureFixture[str]) -> None:
    logs.configure()
    logging.getLogger("kronllm").info("bien")
    logging.getLogger("django.request").error(SECRET)
    logging.getLogger("asyncio").info(SECRET)  # por debajo de aviso, nada ajeno

    output, errors = capsys.readouterr()
    lines = [json.loads(line) for line in output.splitlines()]
    assert [line["logger"] for line in lines] == ["kronllm", "django.request"]
    assert SECRET not in output + errors
    assert errors == ""
