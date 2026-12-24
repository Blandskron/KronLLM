"""Configuración desde el entorno. Un nombre mal escrito es un error, no un valor por defecto.

Los mensajes nombran la variable, nunca su valor: alguien pudo pegar ahí un secreto.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PREFIX = "KRONLLM_"
DATA_DIR = "KRONLLM_DATA_DIR"
MASTER_KEY_FILE = "KRONLLM_MASTER_KEY_FILE"
KNOWN = {DATA_DIR, MASTER_KEY_FILE}


class ConfigurationError(Exception):
    """Algo que debe corregir quien instala. Impide arrancar."""


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    master_key_file: Path
    # Montada desde fuera, como secreto: KronLLM la lee, pero ni la crea ni la rota.
    master_key_is_external: bool


def _path(name: str, value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise ConfigurationError(f"{name}: debe ser una ruta absoluta")
    return path


def load(environment: Mapping[str, str]) -> Settings:
    unknown = sorted(name for name in environment if name.startswith(PREFIX) and name not in KNOWN)
    if unknown:
        raise ConfigurationError(f"variables desconocidas: {', '.join(unknown)}")
    if not environment.get(DATA_DIR):
        raise ConfigurationError(f"{DATA_DIR}: falta la carpeta de datos")
    data_dir = _path(DATA_DIR, environment[DATA_DIR])
    # Definida y vacía es un despliegue roto, no «usa la de siempre».
    external = environment.get(MASTER_KEY_FILE)
    if external is None:
        return Settings(data_dir, data_dir / "master.key", master_key_is_external=False)
    return Settings(data_dir, _path(MASTER_KEY_FILE, external), master_key_is_external=True)
