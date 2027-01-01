"""T2-09: lo que admite cada modelo, de dónde sale, y qué pasa con lo que no admite (ADR-08)."""

import pytest

from protocol.model import Call, Effect, Image, JsonFormat, Loss, Message, Text, Tool, ToolResult
from providers.capabilities import (
    BYTES_PER_TOKEN,
    UNKNOWN,
    Capabilities,
    estimate,
    judge,
    overflow,
    read,
    written,
)

ASK = (Message("user", (Text("hola"),)),)
TOOL = Tool("tiempo", "El tiempo", {"type": "object"})
SCHEMA = JsonFormat({"type": "object"}, "x")
PICTURE = Image(data="AA==", media_type="image/gif")


def test_what_nobody_declared_is_sent_as_it_is() -> None:
    call = Call(ASK, (TOOL,), temperature=0.2, response_format=SCHEMA, max_output_tokens=10**6)
    assert judge(call, UNKNOWN).value == call
    assert judge(call, UNKNOWN).losses == ()
    assert overflow(call, UNKNOWN) is None
    assert UNKNOWN.known() == {}


@pytest.mark.parametrize(
    ("name", "call", "what"),
    [
        ("tools", Call(ASK, (TOOL,)), "tools"),
        ("images", Call((Message("user", (PICTURE,)),)), "imágenes"),
        ("images", Call((Message("tool", (ToolResult("1", (PICTURE,)),)),)), "imágenes"),
        ("json_schema", Call(ASK, response_format=SCHEMA), "json_schema"),
    ],
)
def test_what_changes_the_contract_is_refused(name: str, call: Call, what: str) -> None:
    assert judge(call, Capabilities({name: False})).losses == (Loss(what, Effect.CONTRACT),)
    assert judge(call, Capabilities({name: True})).losses == ()


def test_any_json_is_not_a_schema() -> None:
    call = Call(ASK, response_format=JsonFormat())
    assert judge(call, Capabilities({"json_schema": False})).losses == ()


def test_a_style_setting_is_left_out_and_said() -> None:
    call = Call(ASK, temperature=0.2, top_p=0.9, seed=1)
    judged = judge(call, Capabilities({"temperature": False}))
    assert (judged.value.temperature, judged.value.top_p, judged.value.seed) == (None, None, 1)
    assert judged.losses == (Loss("temperature", Effect.STYLE), Loss("top_p", Effect.STYLE))
    assert judge(Call(ASK), Capabilities({"temperature": False})).losses == ()


def test_what_surely_does_not_fit_is_not_sent() -> None:
    limited = Capabilities({"context_window": 100, "max_output_tokens": 50})
    assert overflow(Call(ASK, max_output_tokens=50), limited) is None
    assert overflow(Call(ASK, max_output_tokens=51), limited) == "max_tokens"
    assert overflow(Call(ASK, max_output_tokens=101), Capabilities({"context_window": 100})) == (
        "max_tokens"
    )
    # Por debajo de lo real: solo se rechaza lo que con seguridad no cabe.
    fits = "x" * (BYTES_PER_TOKEN * 90)
    assert overflow(Call((Message("user", (Text(fits),)),), max_output_tokens=10), limited) is None
    too_much = "x" * (BYTES_PER_TOKEN * 91)
    call = Call((Message("user", (Text(too_much),)),), max_output_tokens=10)
    assert overflow(call, limited) == "messages"


def test_the_estimate_counts_bytes_not_letters() -> None:
    text = "ñ" * BYTES_PER_TOKEN  # dos bytes cada una
    assert estimate(Call((Message("user", (Text(text),)),))) == 2
    assert estimate(Call((Message("user", (PICTURE,)),))) == 0
    assert estimate(Call(ASK, (Tool("f" * BYTES_PER_TOKEN * 3),))) >= 3


def test_each_fact_says_where_it_comes_from() -> None:
    known = Capabilities({"tools": False, "context_window": 8192}).known()
    assert known == {
        "tools": {"value": False, "source": "declared"},
        "context_window": {"value": 8192, "source": "declared"},
    }


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"tools": "no"}, "tools es true o false"),
        ({"context_window": 0}, "context_window es un número entero"),
        ({"context_window": True}, "context_window es un número entero"),
        ({"max_output_tokens": 1.5}, "max_output_tokens es un número entero"),
        ({"vision": True}, "no se conoce la capacidad vision"),
    ],
)
def test_what_is_declared_is_checked(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        read(fields)


def test_what_is_written_down() -> None:
    declared = read({"tools": False, "context_window": 8192})
    assert written(declared) == ["context_window=8192", "tools=false"]
