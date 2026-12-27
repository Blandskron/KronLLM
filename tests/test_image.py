"""Pruebas de la imagen real. Necesitan Docker y ``KRONLLM_TEST_IMAGE=kronllm:<versión>``."""

import json
import os
import subprocess

import pytest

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


CALL = """
import json, sys, time, urllib.error, urllib.request
headers = {"Authorization": "Bearer " + open("/data/key").read().strip()}
request = urllib.request.Request("http://127.0.0.1:8070/v1/models", headers=headers)
for _ in range(200):
    try:
        print(json.load(urllib.request.urlopen(request)))
        break
    except urllib.error.URLError:
        time.sleep(0.1)
"""


def test_serves_and_stops_when_asked() -> None:
    script = (
        "kronllm migrate >/dev/null && kronllm keys create app >/data/key 2>/dev/null"
        ' && { kronllm serve --host 0.0.0.0 & } && python -c "$CALL" && kill $! && wait $!'
    )
    volume = ["--tmpfs=/data:uid=10001,mode=0700", "--env=KRONLLM_DATA_DIR=/data"]
    command = ["docker", "run", "--rm", *HARDENED, *volume, f"--env=CALL={CALL}"]
    command += ["--entrypoint=sh", IMAGE, "-c", script]

    result = subprocess.run(command, capture_output=True, encoding="utf-8", check=False, timeout=90)

    assert result.stdout.strip() == "{'object': 'list', 'data': []}", result.stderr
    assert result.returncode in {0, 143}  # 143: terminó por la señal, después de cerrar
    assert "Traceback" not in result.stderr
