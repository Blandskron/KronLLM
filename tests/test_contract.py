"""Los SDK oficiales juzgan lo que enviamos y leen lo que respondemos.

Necesita ``uv sync --group contract``. No llama a ningún proveedor: comprueba **formas**. Que un
modelo real acepte una firma devuelta solo lo dirá una llamada real (P-04).
"""

import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from samples import ANTHROPIC_HARD, GEMINI_HARD, ask, follow, result, stream
from serving import a_server, an_instance  # noqa: F401
from test_canonical import FULL
from upstream import CALLS as upstream_calls
from upstream import (
    SSE,
    Reply,
    Upstream,
    chat,
    cut_stream,
    embeddings,
    error,
    tool_calls_stream,
)

from gateway.chat_completions import StreamEncoder, build_response, parse_request
from protocol.embeddings import Embed
from protocol.model import Call, JsonFormat
from protocol.reading import wire
from providers import chat_completions, gemini, messages
from providers.embeddings import build_request as build_embeddings
from providers.sse import decode

pydantic = pytest.importorskip("pydantic", reason="sin el grupo contract")
anthropic_types = pytest.importorskip("anthropic.types.message_create_params")
openai = pytest.importorskip("openai")
JAVASCRIPT = Path(__file__).with_name("javascript")
# Las dependencias de los ejemplos de Java y de Go, con su versión y su hash (T2-11).
JAVA = Path(__file__).with_name("java")
GO = Path(__file__).with_name("go")
openai_types = pytest.importorskip("openai.types.chat.completion_create_params")
google_types = pytest.importorskip("google.genai.types")

CALLS = {
    "completa": FULL,
    "de Anthropic": follow(
        messages.parse_response(ANTHROPIC_HARD), result("toolu_1"), result("toolu_2")
    ),
    "de Gemini": follow(gemini.parse_response(GEMINI_HARD), result("fc1"), result("fc2")),
    "en JSON": Call(ask().messages, response_format=JsonFormat()),
}


def settled(value: Any) -> Any:
    """Los SDK declaran ``Iterable``, y pydantic solo valida sus elementos al recorrerlos."""
    if isinstance(value, dict):
        return {key: settled(item) for key, item in value.items()}
    if isinstance(value, Iterable) and not isinstance(value, str):
        return [settled(item) for item in value]
    return value


def accepted(kind: Any, body: Any) -> None:
    """Válido y sin campos de más: un ``TypedDict`` los descarta sin avisar."""
    assert settled(pydantic.TypeAdapter(kind).validate_python(body)) == body


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_anthropic_accepts_the_shape(call: Call) -> None:
    body = messages.build_request(call, "claude", default_max_tokens=100, system_messages=True)
    accepted(anthropic_types.MessageCreateParamsNonStreaming, body.value)


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_openai_accepts_the_shape(call: Call) -> None:
    body = chat_completions.build_request(call, "gpt")
    accepted(openai_types.CompletionCreateParamsNonStreaming, body.value)


@pytest.mark.parametrize("dimensions", [None, 256])
def test_openai_accepts_the_shape_of_embeddings(dimensions: int | None) -> None:
    body = build_embeddings(Embed(("uno", "dos"), dimensions), "gpt")
    accepted(openai.types.EmbeddingCreateParams, body.value)


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_google_accepts_the_shape(call: Call) -> None:
    body: Any = gemini.build_request(call).value
    kinds = {
        "contents": google_types.Content,
        "systemInstruction": google_types.Content,
        "tools": google_types.Tool,
        "toolConfig": google_types.ToolConfig,
        "generationConfig": google_types.GenerationConfig,
    }
    assert body.keys() <= kinds.keys()
    for name, value in body.items():
        for item in value if isinstance(value, list) else [value]:
            # Los tipos de Google rechazan por sí mismos cualquier campo desconocido.
            kinds[name].model_validate(item)


def client(upstream: Upstream) -> Any:
    return openai.OpenAI(base_url=f"{upstream.url}/v1", api_key="prueba", max_retries=0)


QUESTION = {"role": "user", "content": "¿Qué tiempo hace?"}


def test_the_openai_sdk_returns_our_field_untouched(upstream: Upstream) -> None:
    whole = build_response(messages.parse_response(ANTHROPIC_HARD), "alias", 0)
    upstream.reply(Reply(body=wire(whole)), Reply(body=wire(whole)))

    with client(upstream) as sdk:
        answer = sdk.chat.completions.create(model="alias", messages=[QUESTION])
        message = answer.choices[0].message
        # Lo que hace cualquier aplicación: añadir el mensaje recibido al historial.
        sdk.chat.completions.create(model="alias", messages=[QUESTION, message])

    _, call = parse_request(upstream.requests[1].json())
    assert call.losses == ()
    assert call.value.messages[1].content == messages.parse_response(ANTHROPIC_HARD).content


def test_the_openai_sdk_reads_our_stream(upstream: Upstream) -> None:
    encoder = StreamEncoder("alias", 0, include_usage=True)
    events = decode([stream("anthropic_thinking.sse")], messages.StreamDecoder())
    upstream.reply(Reply(headers=SSE, chunks=[encoder.feed(event) for event in events]))

    with (
        client(upstream) as sdk,
        sdk.chat.completions.stream(model="alias", messages=[QUESTION]) as running,
    ):
        message = running.get_final_completion().choices[0].message

    assert message.content.startswith("# No-downtime move")
    assert message.kronllm["blocks"][0]["type"] == "reasoning"


def test_the_openai_sdk_does_not_notice_a_clean_cut(upstream: Upstream) -> None:
    """Por eso el gateway debe avisar **dentro** del stream si el proveedor se corta."""
    first = b'data: {"id":"1","object":"chat.completion.chunk","created":0,"model":"m","choices":'
    first += (
        b'[{"index":0,"delta":{"role":"assistant","content":"Media"},"finish_reason":null}]}\n\n'
    )
    warning = b'data: {"error":{"message":"cortado","code":"upstream_interrupted"}}\n\n'
    upstream.reply(Reply(headers=SSE, chunks=[first]), Reply(headers=SSE, chunks=[first, warning]))

    with client(upstream) as sdk:
        silent = list(sdk.chat.completions.create(model="m", messages=[QUESTION], stream=True))
        assert [chunk.choices[0].finish_reason for chunk in silent] == [None]
        with pytest.raises(openai.APIError):
            list(sdk.chat.completions.create(model="m", messages=[QUESTION], stream=True))


# --- El SDK de OpenAI contra el servidor de verdad


database = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def sdk(serve: Any, **options: Any) -> Any:
    ours = serve()
    return openai.OpenAI(base_url=f"http://127.0.0.1:{ours.port}/v1", api_key=ours.key, **options)


@database
def test_the_openai_sdk_talks_to_the_server(serve: Any, upstream: Upstream) -> None:
    function = {"name": "get_weather", "parameters": {"type": "object", "properties": {}}}
    tools = [{"type": "function", "function": function}]
    with sdk(serve, max_retries=0) as client:
        assert [model.id for model in client.models.list()] == ["asistente", "local"]
        assert client.models.retrieve("local").id == "local"

        upstream.reply(chat("Hola"), tool_calls_stream())
        whole = client.chat.completions.create(model="asistente", messages=[QUESTION])
        assert whole.choices[0].message.content == "Hola"
        assert whole.usage.total_tokens == 9
        assert len(whole._request_id) == 32
        with client.chat.completions.stream(
            model="asistente", messages=[QUESTION], tools=tools
        ) as running:
            message = running.get_final_completion().choices[0].message
        found = [(c.id, c.function.name, c.function.arguments) for c in message.tool_calls]
        assert found == upstream_calls

        class Forecast(pydantic.BaseModel):  # type: ignore[misc, name-defined]
            zona: str
            grados: float

        upstream.reply(chat('{"zona": "París", "grados": 15}'))
        parsed = client.chat.completions.parse(
            model="asistente", messages=[QUESTION], response_format=Forecast
        )
        assert parsed.choices[0].message.parsed == Forecast(zona="París", grados=15)
        sent = upstream.requests[-1].json()["response_format"]["json_schema"]
        assert (sent["name"], sent["strict"]) == ("Forecast", True)
        assert sent["schema"]["required"] == ["zona", "grados"]

        # El SDK pide base64 y lo convierte él.
        upstream.reply(embeddings([0.5, -1.0]))
        vectors = client.embeddings.create(model="asistente", input="uno")
        assert list(vectors.data[0].embedding) == [0.5, -1.0]


@database
def test_the_openai_sdk_understands_our_errors(serve: Any, upstream: Upstream) -> None:
    with sdk(serve, max_retries=0) as client:
        with pytest.raises(openai.NotFoundError) as missing:
            client.chat.completions.create(model="otro", messages=[QUESTION])
        assert (missing.value.code, missing.value.param) == ("model_not_found", "model")
        assert len(missing.value.request_id) == 32
        with pytest.raises(openai.AuthenticationError):
            client.with_options(api_key="kllm_mala").models.list()
        upstream.reply(cut_stream("Media"))
        with pytest.raises(openai.APIError) as cut:
            list(
                client.chat.completions.create(model="asistente", messages=[QUESTION], stream=True)
            )
        assert cut.value.code == "provider_interrupted"


@database
def test_the_openai_sdk_does_not_pay_twice(serve: Any, upstream: Upstream) -> None:
    """Por su cuenta repetiría cualquier 5xx. Solo le dejamos con lo que no se cobró."""
    with sdk(serve, max_retries=1) as client:
        # El 503 lo repite KronLLM dos veces, y pide al SDK que no lo repita además (T3-02).
        for reply, sent in ((error(504), 1), (error(500), 1), (error(503), 3)):
            upstream.requests.clear()
            upstream.always(reply)
            with pytest.raises(openai.APIStatusError):
                client.chat.completions.create(model="asistente", messages=[QUESTION])
            assert len(upstream.requests) == sent


def variables(port: int, key: str) -> dict[str, str]:
    return {
        "LLM_BASE_URL": f"http://127.0.0.1:{port}/v1",
        "LLM_API_KEY": key,
        "LLM_MODEL": "asistente",
    }


def example(language: str) -> str:
    manual = (Path(__file__).parent.parent / "docs/integrar.md").read_text(encoding="utf-8")
    step = manual[manual.index("## 2. Preparar") : manual.index("## 3.")]
    [found] = re.findall(rf"^```{language}\n(.*?)^```$", step, re.MULTILINE | re.DOTALL)
    return str(found)


@database
def test_the_python_example_of_the_manual_works(
    serve: Any, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1-15: el ejemplo de docs/integrar.md, tal cual, con sus tres variables."""
    ours = serve()
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{ours.port}/v1")
    monkeypatch.setenv("LLM_API_KEY", ours.key)
    monkeypatch.setenv("LLM_MODEL", "asistente")
    upstream.reply(chat("Hola"))

    names: dict[str, Any] = {}
    exec(example("python"), names)  # noqa: S102 - el manual es nuestro, y se ejecuta para probarlo

    assert names["answer"].choices[0].message.content == "Hola"
    assert upstream.requests[-1].json()["model"] == "modelo-real"


@database
@pytest.mark.skipif(
    not (JAVASCRIPT / "node_modules").is_dir(), reason="sin «npm ci» en tests/javascript"
)
def test_the_javascript_example_of_the_manual_works(
    serve: Any, upstream: Upstream, tmp_path: Path
) -> None:
    """T1-15: el de docs/integrar.md, tal cual, con el SDK oficial de JavaScript."""
    ours = serve()
    upstream.reply(chat("Hola"))
    # Junto a sus dependencias, que Node busca subiendo desde el archivo.
    (tmp_path / "node_modules").symlink_to(JAVASCRIPT / "node_modules")
    script = tmp_path / "ejemplo.mjs"
    script.write_text(
        example("javascript") + "console.log(answer.choices[0].message.content);\n",
        encoding="utf-8",
    )
    variables = {
        "LLM_BASE_URL": f"http://127.0.0.1:{ours.port}/v1",
        "LLM_API_KEY": ours.key,
        "LLM_MODEL": "asistente",
    }
    environment = {"PATH": os.environ.get("PATH", ""), **variables}

    done = subprocess.run(
        ["node", script], capture_output=True, encoding="utf-8", env=environment, check=False
    )

    assert (done.returncode, done.stdout) == (0, "Hola\n"), done.stderr
    assert upstream.requests[-1].json()["model"] == "modelo-real"


@database
def test_the_langchain_example_of_the_manual_works(
    serve: Any, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T2-11: el de docs/integrar.md, tal cual, con ``langchain-openai``."""
    ours = serve()
    for name, value in variables(ours.port, ours.key).items():
        monkeypatch.setenv(name, value)
    upstream.reply(chat("Hola"))

    names: dict[str, Any] = {}
    exec(example("py"), names)  # noqa: S102 - el manual es nuestro, y se ejecuta para probarlo

    assert names["answer"].content == "Hola"
    assert upstream.requests[-1].json()["model"] == "modelo-real"


@database
@pytest.mark.skipif(
    not (JAVA / "target" / "dependency").is_dir(),
    reason="sin «mvn dependency:copy-dependencies» en tests/java",
)
def test_the_java_example_of_the_manual_works(
    serve: Any, upstream: Upstream, tmp_path: Path
) -> None:
    """T2-11: el de docs/integrar.md, tal cual, con el SDK oficial de Java."""
    ours = serve()
    upstream.reply(chat("Hola"))
    source = tmp_path / "Ejemplo.java"
    source.write_text(example("java"), encoding="utf-8")
    classpath = os.pathsep.join(
        str(jar) for jar in sorted((JAVA / "target/dependency").glob("*.jar"))
    )

    done = subprocess.run(
        ["java", "-cp", classpath, source],
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, **variables(ours.port, ours.key)},
        check=False,
    )

    assert (done.returncode, done.stdout) == (0, "Hola\n"), done.stderr
    assert upstream.requests[-1].json()["model"] == "modelo-real"


@database
@pytest.mark.skipif(not shutil.which("go"), reason="sin Go")
def test_the_go_example_of_the_manual_works(serve: Any, upstream: Upstream, tmp_path: Path) -> None:
    """T2-11: el de docs/integrar.md, tal cual, con el SDK oficial de Go."""
    ours = serve()
    upstream.reply(chat("Hola"))
    for name in ("go.mod", "go.sum"):
        shutil.copy(GO / name, tmp_path / name)
    (tmp_path / "main.go").write_text(example("go"), encoding="utf-8")
    # Solo lo que dice go.sum, y sin cambiar a otra versión de Go.
    environment = {**os.environ, "GOFLAGS": "-mod=readonly", "GOTOOLCHAIN": "local"}

    done = subprocess.run(
        ["go", "run", "."],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        env={**environment, **variables(ours.port, ours.key)},
        check=False,
    )

    assert (done.returncode, done.stdout) == (0, "Hola\n"), done.stderr
    assert upstream.requests[-1].json()["model"] == "modelo-real"
