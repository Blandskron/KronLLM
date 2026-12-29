"""Pruebas de la imagen real. Necesitan Docker y ``KRONLLM_TEST_IMAGE=kronllm:<versión>``."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from installation.guide import compose, manual

IMAGE = os.environ.get("KRONLLM_TEST_IMAGE", "")
# Lo más estricto que se puede pedir a un contenedor sin que deje de funcionar.
HARDENED = [
    *("--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"),
    *("--tmpfs=/tmp", "--network=none"),
]

pytestmark = pytest.mark.skipif(not IMAGE, reason="sin KRONLLM_TEST_IMAGE")


def run(*arguments: str, entrypoint: str = "kronllm") -> subprocess.CompletedProcess[str]:
    command = ["docker", "run", "--rm", *HARDENED, "--entrypoint", entrypoint, IMAGE, *arguments]
    return subprocess.run(command, capture_output=True, encoding="utf-8", check=False)


def test_runs_without_privileges_network_nor_writable_root() -> None:
    result = run("--version")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"kronllm {IMAGE.partition(':')[2]}"
    assert run("-u", entrypoint="id").stdout.strip() == "10001"
    assert "Read-only" in run("/opt/x", entrypoint="touch").stderr


def test_has_no_package_installer() -> None:
    assert "No module named pip" in run("-m", "pip", entrypoint="python").stderr
    assert run("-c", "command -v uv pip", entrypoint="sh").stdout == ""


def test_metadata_identifies_the_build() -> None:
    result = subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True, encoding="utf-8", check=True
    )
    config = json.loads(result.stdout)[0]["Config"]
    labels = {key.rpartition(".")[2]: value for key, value in config["Labels"].items()}

    assert config["User"] == "10001:10001"
    assert labels["version"] == IMAGE.partition(":")[2]
    assert labels["licenses"] == "Apache-2.0"
    assert labels["revision"] != "unknown"


def test_prepares_an_instance_and_keeps_its_files_private() -> None:
    script = "kronllm migrate && kronllm setup-code 2>/dev/null && stat -c %a /data/*"
    volume = ["--tmpfs=/data:uid=10001,mode=0700", "--env=KRONLLM_DATA_DIR=/data"]
    command = ["docker", "run", "--rm", *HARDENED, *volume, "--entrypoint=sh", IMAGE, "-c", script]

    result = subprocess.run(command, capture_output=True, encoding="utf-8", check=False)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines[2]) == 34
    assert set(lines[3:]) == {"600"}


# Dentro del contenedor, con el proveedor simulado al lado: no hay red.
INSTALL = """
import json, os, subprocess, sys, time, urllib.error, urllib.request
sys.path.insert(0, "/simulated")
from upstream import Reply, chat, running

def kronllm(*arguments):
    done = subprocess.run(["kronllm", *arguments], stdout=subprocess.PIPE, text=True)
    assert done.returncode == 0, (arguments, done.stdout)
    return done.stdout.strip()

with running() as provider:
    os.environ["KRONLLM_PRIVATE_PROVIDERS"] = f"127.0.0.1:{provider.port}"
    open("/data/credential", "w").write("sk-inventada")
    open("/data/kronllm.toml", "w").write(f'''
[providers.nube]
kind = "openai-compatible"
base_url = "{provider.url}/v1"
credential_file = "credential"
[aliases.asistente]
provider = "nube"
model = "modelo-real"
''')
    kronllm("migrate")
    kronllm("apply", "--file", "/data/kronllm.toml")
    key = kronllm("keys", "create", "app")
    provider.reply(Reply(body=b'{"data": [{"id": "modelo-real"}]}'), chat("Hola"))
    assert json.loads(kronllm("doctor", "--json"))["ok"]
    journal = open("/data/journal", "w+")
    server = subprocess.Popen(["kronllm", "serve", "--host", "0.0.0.0"], stdout=journal)
    question = {"model": "asistente", "messages": [{"role": "user", "content": "Hola"}]}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    address = "http://127.0.0.1:8070/v1/chat/completions"
    request = urllib.request.Request(address, json.dumps(question).encode(), headers)
    for _ in range(200):
        try:
            print(json.load(urllib.request.urlopen(request))["choices"][0]["message"]["content"])
            break
        except urllib.error.URLError:
            time.sleep(0.1)
    for probe in ("live", "ready"):
        assert urllib.request.urlopen(f"http://127.0.0.1:8070/health/{probe}").status == 200
    server.terminate()
    assert server.wait(20) in {0, -15}  # -15: terminó por la señal, después de cerrar
    journal.seek(0)
    [line] = map(json.loads, journal)
    assert (line["alias"], line["status"]) == ("asistente", 200)
    # Al apagar se guarda lo pendiente.
    [spent] = json.loads(kronllm("usage", "--json"))["totals"]
    assert (spent["requests"], spent["input_tokens"]) == (1, 7)
"""


def test_from_an_empty_volume_to_an_answer() -> None:
    simulated = Path(__file__).with_name("upstream.py")
    volume = ["--tmpfs=/data:uid=10001,mode=0700", "--env=KRONLLM_DATA_DIR=/data"]
    volume += [f"--volume={simulated}:/simulated/upstream.py:ro"]
    command = ["docker", "run", "--rm", *HARDENED, *volume, "--entrypoint=python", IMAGE]

    result = subprocess.run(
        [*command, "-c", INSTALL], capture_output=True, encoding="utf-8", check=False, timeout=90
    )

    assert (result.returncode, result.stdout.strip()) == (0, "Hola"), result.stderr
    assert "Traceback" not in result.stderr


def test_carries_its_manual_for_whoever_does_not_clone() -> None:
    """T1-15: «kronllm guide», sin datos, configuración ni red."""
    assert run("guide").stdout == manual()
    assert run("guide", "--compose").stdout == compose()
