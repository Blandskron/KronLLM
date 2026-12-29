"""T1-15: cada orden del paso 1 de docs/integrar.md, tal cual y en su orden, contra la imagen.

Necesita Docker con Compose y ``KRONLLM_TEST_IMAGE=kronllm:<versión>``, ya construida. Usa el
``kronllm.toml`` del manual; ningún proveedor responde, así que ``doctor`` dice que no llega.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
IMAGE = os.environ.get("KRONLLM_TEST_IMAGE", "")
MANUAL = ROOT / "docs/integrar.md"


def step_one() -> str:
    """Del paso 1 hasta «Sin Docker», que se prueba en la suite y no aquí."""
    text = MANUAL.read_text(encoding="utf-8")
    return text[text.index("## 1. Poner en marcha") : text.index("### Sin Docker")]


def blocks(text: str, kind: str) -> list[str]:
    return re.findall(rf"^```{kind}\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)


def orders(text: str) -> list[str]:
    """Las líneas de los bloques ``bash``, sin sus comentarios."""
    found = []
    for block in blocks(text, "bash"):
        for line in block.splitlines():
            if line := re.sub(r"\s+#.*$", "", line).strip():
                found.append(line)
    return found


def permissions(text: str) -> list[str]:
    """Lo que el manual pide en Linux para que el contenedor lea las carpetas del usuario."""
    return re.findall(r"`(setfacl [^`]+)`", text)


def test_the_manual_has_what_this_test_runs() -> None:
    text = step_one()

    assert len(blocks(text, "toml")) == 1
    assert any("keys create" in line for line in orders(text))
    assert any(" restore " in line for line in orders(text))
    assert len(permissions(text)) == 2


def run(line: str, folder: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", line],
        cwd=folder,
        env=environment,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=180,
    )


@pytest.mark.skipif(not IMAGE, reason="sin KRONLLM_TEST_IMAGE")
@pytest.mark.skipif(os.name != "posix" or not shutil.which("setfacl"), reason="Linux, con setfacl")
def test_every_order_of_step_one_works(tmp_path: Path) -> None:
    text = step_one()
    shutil.copy(ROOT / "compose.yaml", tmp_path)
    # Compose lo lee solo, junto a compose.yaml: la imagen de la CI, sin construir otra.
    override = {"services": {"kronllm": {"image": IMAGE, "pull_policy": "never"}}}
    (tmp_path / "compose.override.yaml").write_text(json.dumps(override), encoding="utf-8")
    (tmp_path / "kronllm").mkdir()
    [declared] = blocks(text, "toml")
    (tmp_path / "kronllm/kronllm.toml").write_text(declared, encoding="utf-8")
    (tmp_path / "kronllm/groq").write_text("gsk-inventada", encoding="utf-8")
    environment = {name: value for name, value in os.environ.items() if name[:8] != "KRONLLM_"}
    environment["COMPOSE_PROJECT_NAME"] = f"kronllm-manual-{secrets.token_hex(4)}"
    try:
        for line in orders(text):
            if " apply" in line or " restore " in line:
                for command in permissions(text):
                    folders = command.split()[4:]
                    if all((tmp_path / folder).exists() for folder in folders):
                        assert run(command, tmp_path, environment).returncode == 0
            done = run(line, tmp_path, environment)
            assert "Traceback" not in done.stderr, line
            if "doctor" in line:
                # Sin red no llega a los proveedores: lo demás tiene que estar bien.
                checks = {check["check"]: check for check in json.loads(done.stdout)["checks"]}
                assert checks["database"]["status"] == checks["master_key"]["status"] == "ok"
                assert checks["key"]["status"] == "ok"
                continue
            assert done.returncode == 0, (line, done.stderr)

        assert (tmp_path / "kronllm/clave").read_text(encoding="ascii").startswith("kllm_")
        assert {path.name for path in (tmp_path / "copias").iterdir()} == {"copia.sqlite3"}
        listed = run("docker compose exec -T kronllm kronllm keys list", tmp_path, environment)
        assert "  app  " in listed.stdout  # la clave volvió con la copia
    finally:
        run("docker compose down --volumes --timeout 30", tmp_path, environment)
