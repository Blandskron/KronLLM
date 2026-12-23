"""Configuración desde el entorno. Un nombre mal escrito es un error, no un valor por defecto.

Los mensajes nombran la variable, nunca su valor: alguien pudo pegar ahí un secreto.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from core.secret import Secret

PREFIX = "KRONLLM_"
DATA_DIR = "KRONLLM_DATA_DIR"
MASTER_KEY_FILE = "KRONLLM_MASTER_KEY_FILE"
DATABASE_URL = "KRONLLM_DATABASE_URL"
KNOWN = {DATA_DIR, MASTER_KEY_FILE, DATABASE_URL}
POSTGRES_OPTIONS = {"sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout"}


class ConfigurationError(Exception):
    """Algo que debe corregir quien instala. Impide arrancar."""


@dataclass(frozen=True)
class PostgreSQL:
    host: str
    port: int
    name: str
    user: str
    password: Secret[str]
    options: Mapping[str, str]


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    master_key_file: Path
    # Montada desde fuera, como secreto: KronLLM la lee, pero ni la crea ni la rota.
    master_key_is_external: bool
    # Sin ella, SQLite en la carpeta de datos (ADR-03).
    postgresql: PostgreSQL | None


def _path(name: str, value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise ConfigurationError(f"{name}: debe ser una ruta absoluta")
    return path


def _postgresql(value: str | None) -> PostgreSQL | None:
    if value is None:
        return None
    wrong = ConfigurationError(
        f"{DATABASE_URL}: debe tener la forma postgresql://usuario:clave@servidor:puerto/base"
    )
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
        options = dict(parse_qsl(parts.query, strict_parsing=bool(parts.query)))
    except ValueError:
        raise wrong from None
    name = unquote(parts.path.removeprefix("/"))
    if parts.scheme not in {"postgresql", "postgres"} or not host or not name or parts.fragment:
        raise wrong
    if not options.keys() <= POSTGRES_OPTIONS:
        allowed = ", ".join(sorted(POSTGRES_OPTIONS))
        raise ConfigurationError(f"{DATABASE_URL}: solo admite las opciones {allowed}")
    password = Secret(unquote(parts.password or ""))
    return PostgreSQL(host, port or 5432, name, unquote(parts.username or ""), password, options)


def load(environment: Mapping[str, str]) -> Settings:
    unknown = sorted(name for name in environment if name.startswith(PREFIX) and name not in KNOWN)
    if unknown:
        raise ConfigurationError(f"variables desconocidas: {', '.join(unknown)}")
    if not environment.get(DATA_DIR):
        raise ConfigurationError(f"{DATA_DIR}: falta la carpeta de datos")
    data_dir = _path(DATA_DIR, environment[DATA_DIR])
    # Definida y vacía es un despliegue roto, no «usa la de siempre».
    external = environment.get(MASTER_KEY_FILE)
    key = data_dir / "master.key" if external is None else _path(MASTER_KEY_FILE, external)
    return Settings(
        data_dir=data_dir,
        master_key_file=key,
        master_key_is_external=external is not None,
        postgresql=_postgresql(environment.get(DATABASE_URL)),
    )
