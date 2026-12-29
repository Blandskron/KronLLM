"""T1-15: ``kronllm guide`` escribe el manual y su Compose sin el repositorio ni configuración."""

import re
import subprocess
from importlib.metadata import version
from pathlib import Path

from terminal import PROGRAM, environment

from installation.guide import REPOSITORY, compose, manual

ROOT = Path(__file__).parent.parent


def guide(*arguments: str) -> str:
    # Sin KRONLLM_DATA_DIR: se pide antes de instalar nada.
    bare = {name: value for name, value in environment(ROOT).items() if name[:8] != "KRONLLM_"}
    done = subprocess.run(
        [*PROGRAM, "guide", *arguments], capture_output=True, env=bare, cwd="/", check=False
    )
    assert (done.returncode, done.stderr) == (0, b"")
    return done.stdout.decode("utf-8")


def test_it_writes_the_manual_without_configuration() -> None:
    written = guide()

    assert written == manual()
    assert written.startswith("# Integrar KronLLM en un proyecto\n")
    assert "kronllm keys create" in written


def test_every_link_of_the_manual_leads_somewhere_without_the_repository() -> None:
    links = re.findall(r"\]\(([^)\s]+)\)", manual())

    assert links
    for link in links:
        if link.startswith(REPOSITORY):
            assert (ROOT / link.removeprefix(REPOSITORY).partition("#")[0]).exists(), link
        else:
            assert link.startswith(("https://", "#")), link


def test_its_compose_uses_the_published_image_of_this_version() -> None:
    written = guide("--compose")
    original = (ROOT / "compose.yaml").read_text(encoding="utf-8")

    assert written == compose()
    assert f"    image: blandskron/kronllm:{version('kronllm')}\n" in written
    assert "build:" not in written
    # Lo demás, igual: un cambio en compose.yaml llega también a quien no clona.
    kept = [line for line in written.splitlines() if not line.startswith(("#", "    image:"))]
    assert kept == [
        line
        for line in original[original.index("services:") :].splitlines()
        if not line.startswith(("    build:", "    image:"))
    ]
