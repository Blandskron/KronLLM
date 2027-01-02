"""T1-11: el Compose, de un volumen vacío a una respuesta, y su copia, que vuelve en otro volumen.

Necesitan Docker con Compose y ``KRONLLM_TEST_IMAGE=kronllm:<versión>``, ya construida. El
proveedor simulado corre dentro del contenedor: no hace falta red.
"""

import json
import os
import platform
import secrets
import subprocess
import time
from collections.abc import Iterator
from http.client import HTTPConnection
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
IMAGE = os.environ.get("KRONLLM_TEST_IMAGE", "")
SIMULATED = 18080
# Lo que tarda en estar listo, desde un volumen vacío y con la imagen ya construida.
READY_WITHIN = 60

pytestmark = pytest.mark.skipif(not IMAGE, reason="sin KRONLLM_TEST_IMAGE")

DECLARED = f"""
[providers.nube]
kind = "openai-compatible"
base_url = "http://127.0.0.1:{SIMULATED}/v1"
credential_file = "credencial"

[aliases.asistente]
provider = "nube"
model = "modelo-real"
"""

# Dentro del contenedor, contra el «serve» del Compose.
ASK = f"""
import json, sys, urllib.request
sys.path.insert(0, "/simulated")
from upstream import Reply, chat, running

with running(port={SIMULATED}) as provider:
    provider.reply(chat("Hola"))
    question = {{"model": "asistente", "messages": [{{"role": "user", "content": "Hola"}}]}}
    headers = {{"Authorization": f"Bearer {{sys.argv[1]}}", "Content-Type": "application/json"}}
    request = urllib.request.Request(
        "http://127.0.0.1:8070/v1/chat/completions", json.dumps(question).encode(), headers
    )
    print(json.load(urllib.request.urlopen(request))["choices"][0]["message"]["content"])
"""
MODELS = """
import json, sys, urllib.request
headers = {"Authorization": f"Bearer {sys.argv[1]}"}
request = urllib.request.Request("http://127.0.0.1:8070/v1/models", headers=headers)
print(" ".join(model["id"] for model in json.load(urllib.request.urlopen(request))["data"]))
"""


class Compose:
    def __init__(self, folder: Path, private_provider: str = f"127.0.0.1:{SIMULATED}") -> None:
        self.name = f"kronllm-prueba-{secrets.token_hex(4)}"
        self.override = folder / "compose.override.yaml"
        config, simulated = folder / "config", Path(__file__).with_name("upstream.py")
        # JSON es YAML: sin escapar rutas a mano.
        service = {
            "image": IMAGE,
            "pull_policy": "never",
            "environment": {"KRONLLM_PRIVATE_PROVIDERS": private_provider},
            # Sintaxis larga: no depende de cómo representa cada SO la unidad de disco.
            "volumes": [
                {"type": "bind", "source": str(config), "target": "/config", "read_only": True},
                {
                    "type": "bind",
                    "source": str(simulated),
                    "target": "/simulated/upstream.py",
                    "read_only": True,
                },
            ],
        }
        self.override.write_text(json.dumps({"services": {"kronllm": service}}), encoding="utf-8")

    def __call__(self, *arguments: str | Path, check: bool = True) -> str:
        files = ("-f", ROOT / "compose.yaml", "-f", self.override)
        command = ["docker", "compose", "-p", self.name, *files, *arguments]
        done = subprocess.run(
            list(map(str, command)), capture_output=True, encoding="utf-8", check=False, timeout=180
        )
        assert not check or done.returncode == 0, done.stderr
        assert "Traceback" not in done.stderr
        return done.stdout.strip()

    def kronllm(self, *arguments: str) -> str:
        return self("exec", "-T", "kronllm", "kronllm", *arguments)

    def python(self, script: str, *arguments: str) -> str:
        return self("exec", "-T", "kronllm", "python", "-c", script, *arguments)

    def up(self) -> float:
        started = time.monotonic()
        self("up", "--detach", "--wait", "--no-build")
        return time.monotonic() - started


@pytest.fixture
def compose(tmp_path: Path) -> Iterator[Compose]:
    config = tmp_path / "config"
    config.mkdir()
    (config / "kronllm.toml").write_text(DECLARED, encoding="utf-8")
    (config / "credencial").write_text("sk-inventada", encoding="utf-8")
    # El contenedor lee como el usuario 10001, que en Linux no es el de la carpeta.
    for path in (tmp_path, config, *config.iterdir()):
        path.chmod(0o755 if path.is_dir() else 0o644)
    running = Compose(tmp_path)
    try:
        yield running
    finally:
        running("down", "--volumes", "--timeout", "30", check=False)


def summary(line: str) -> None:
    """En la CI de GitHub, en el resumen del trabajo: así se publica la medida."""
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as file:
            file.write(f"{line}\n")


def test_from_an_empty_volume_to_an_answer_and_back_from_a_copy(
    compose: Compose, tmp_path: Path
) -> None:
    seconds = compose.up()

    summary(f"KronLLM, listo con Compose desde un volumen vacío: {seconds:.1f} s ({IMAGE})")
    assert seconds < READY_WITHIN
    compose.kronllm("apply")  # sin --file: el de /config, sin reiniciar
    key = compose.kronllm("keys", "create", "app")
    assert compose.python(ASK, key) == "Hola"

    compose.kronllm("backup", "/data/copia.sqlite3")
    copies = tmp_path / "copias"
    copies.mkdir()
    for name in ("copia.sqlite3", "master.key"):
        compose("cp", f"kronllm:/data/{name}", copies / name)
        (copies / name).chmod(0o644)
    copies.chmod(0o755)
    compose("down", "--volumes")

    restore = ("restore", "/copias/copia.sqlite3", "--key", "/copias/master.key")
    compose("run", "--rm", "--no-deps", "--volume", f"{copies}:/copias:ro", "kronllm", *restore)
    compose.up()

    assert compose.python(MODELS, key) == "asistente"


def test_it_stops_on_time_and_keeps_what_it_counted(compose: Compose) -> None:
    compose.up()
    compose.kronllm("apply")
    key = compose.kronllm("keys", "create", "app")
    assert compose.python(ASK, key) == "Hola"

    compose("stop", "--timeout", "30")
    compose.up()

    [spent] = json.loads(compose.kronllm("usage", "--json"))["totals"]
    assert (spent["name"], spent["requests"]) == ("asistente", 1)


# Prueba voluntaria de escritorio: nunca descarga un modelo ni usa una clave de proveedor.
# Se ejecuta en Windows/macOS reales y se conserva la evidencia por separado de la CI simulada.
OLLAMA_MODEL = os.environ.get("KRONLLM_TEST_OLLAMA_MODEL", "")


@pytest.mark.skipif(not OLLAMA_MODEL, reason="sin KRONLLM_TEST_OLLAMA_MODEL local")
def test_desktop_from_empty_volume_to_local_ollama(tmp_path: Path) -> None:
    system = platform.system()
    assert system in {"Windows", "Darwin"}, "Se necesita un escritorio Windows o macOS"
    # No se inicia ni se configura Ollama; debe estar sirviendo un modelo descargado.
    ollama = HTTPConnection("127.0.0.1", 11434, timeout=10)
    try:
        ollama.request("GET", "/api/tags")
        response = ollama.getresponse()
        assert response.status == 200
        models = json.loads(response.read())["models"]
    finally:
        ollama.close()
    assert any(item["name"] == OLLAMA_MODEL for item in models), "Modelo local no instalado"
    assert not any(
        item["name"] == OLLAMA_MODEL and (item.get("remote_model") or item.get("remote_host"))
        for item in models
    ), "No se admiten modelos remotos"
    assert not OLLAMA_MODEL.endswith(("-cloud", ":cloud")), "No se admiten modelos de nube"

    config = tmp_path / "config"
    config.mkdir()
    (config / "kronllm.toml").write_text(
        '[providers.casa]\nkind = "ollama"\n'
        'base_url = "http://host.docker.internal:11434/v1"\nboundary = "local"\n'
        '[aliases.asistente]\nprovider = "casa"\n'
        f"model = {json.dumps(OLLAMA_MODEL)}\n",
        encoding="utf-8",
    )
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE],
        encoding="utf-8",
        timeout=30,
    ).strip()
    compose_version = subprocess.check_output(
        ["docker", "compose", "version", "--short"], encoding="utf-8", timeout=30
    ).strip()
    desktop = Compose(tmp_path, "host.docker.internal:11434")
    try:
        seconds = desktop.up()
        assert seconds < READY_WITHIN
        desktop.kronllm("apply")
        key = desktop.kronllm("keys", "create", "app")
        # Llamada desde el host, no desde el contenedor: comprueba también el puerto publicado.
        connection = HTTPConnection("127.0.0.1", 8070, timeout=180)
        started = time.monotonic()
        try:
            connection.request(
                "POST",
                "/v1/chat/completions",
                json.dumps(
                    {
                        "model": "asistente",
                        "messages": [{"role": "user", "content": "Responde con un saludo breve."}],
                        "max_tokens": 32,
                    }
                ),
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            )
            answer = connection.getresponse()
            assert answer.status == 200
            content = json.loads(answer.read())["choices"][0]["message"]["content"]
            assert isinstance(content, str)
            assert content.strip(), "Respuesta vacía"
        finally:
            connection.close()
        elapsed = time.monotonic() - started
        result = (
            f"{system} {platform.release()} {platform.machine()}, Compose {compose_version}, "
            f"imagen {IMAGE} ({image_id}): "
            f"Compose listo en {seconds:.1f} s; respuesta real en {elapsed:.1f} s "
            f"(modelo local {OLLAMA_MODEL})."
        )
        print(result)
        summary(result)
    finally:
        desktop("down", "--volumes", "--timeout", "30", check=False)
