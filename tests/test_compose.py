"""T1-11: el Compose, de un volumen vacío a una respuesta, y su copia, que vuelve en otro volumen.

Necesitan Docker con Compose y ``KRONLLM_TEST_IMAGE=kronllm:<versión>``, ya construida. El
proveedor simulado corre dentro del contenedor: no hace falta red.
"""

import json
import os
import secrets
import subprocess
import time
from collections.abc import Iterator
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
    def __init__(self, folder: Path) -> None:
        self.name = f"kronllm-prueba-{secrets.token_hex(4)}"
        self.override = folder / "compose.override.yaml"
        config, simulated = folder / "config", Path(__file__).with_name("upstream.py")
        # JSON es YAML: sin escapar rutas a mano.
        service = {
            "image": IMAGE,
            "environment": {"KRONLLM_PRIVATE_PROVIDERS": f"127.0.0.1:{SIMULATED}"},
            "volumes": [f"{config}:/config:ro", f"{simulated}:/simulated/upstream.py:ro"],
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
