"""``kronllm guide``: el manual de integración y su Compose, sin clonar el repositorio (T1-15).

Los dos van dentro del paquete, copiados al construirlo de ``docs/integrar.md`` y
``compose.yaml``: no hay una segunda versión que mantener. Desde el repositorio sin construir,
se leen los originales.
"""

import posixpath
import re
from importlib import resources
from importlib.metadata import version
from pathlib import Path

# Sin la versión todavía: hasta la 0.1 no hay etiquetas.
REPOSITORY = "https://github.com/Blandskron/KronLLM/blob/main/"
ORIGINALS = {"integrar.md": "docs/integrar.md", "compose.yaml": "compose.yaml"}
LINK = re.compile(r"\]\((?!https?:|mailto:|#)([^)\s]+)\)")
BUILD = "    build: .\n    image: kronllm:local\n"


def _read(name: str) -> str:
    packaged = resources.files("installation") / "manual" / name
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    return (Path(__file__).parent.parent / ORIGINALS[name]).read_text(encoding="utf-8")


def manual() -> str:
    """Con los enlaces a otros documentos hacia GitHub: sin el repositorio no llevan a nada."""

    def absolute(found: re.Match[str]) -> str:
        return f"]({REPOSITORY}{posixpath.normpath(posixpath.join('docs', found[1]))})"

    return LINK.sub(absolute, _read("integrar.md"))


def compose() -> str:
    """El del repositorio, con la imagen publicada de esta versión en vez de construirla."""
    text = _read("compose.yaml")
    if BUILD not in text:
        raise RuntimeError("compose.yaml ya no tiene la forma que espera «kronllm guide»")
    services = text[text.index("services:") :]
    number = version("kronllm")
    image = f"    image: blandskron/kronllm:{number}\n"
    header = (
        f"# KronLLM {number}, de «kronllm guide --compose». Qué hace cada parte, en el manual:\n"
        "# «kronllm guide». Desde esta carpeta: docker compose up -d --wait\n"
    )
    return header + services.replace(BUILD, image)
