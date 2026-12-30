"""Configuración desde el entorno. Un nombre mal escrito es un error, no un valor por defecto.

Los mensajes nombran la variable, nunca su valor: alguien pudo pegar ahí un secreto.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from core.secret import Secret

PREFIX = "KRONLLM_"
DATA_DIR = "KRONLLM_DATA_DIR"
MASTER_KEY_FILE = "KRONLLM_MASTER_KEY_FILE"
DATABASE_URL = "KRONLLM_DATABASE_URL"
PUBLIC_URL = "KRONLLM_PUBLIC_URL"
PRIVATE_PROVIDERS = "KRONLLM_PRIVATE_PROVIDERS"
KEEP_REQUESTS = "KRONLLM_KEEP_REQUESTS_DAYS"
METRICS_TOKEN_FILE = "KRONLLM_METRICS_TOKEN_FILE"  # noqa: S105 (el nombre, no el token)
MIN_TOKEN, MAX_TOKEN = 32, 256
OTLP_ENDPOINT = "KRONLLM_OTLP_ENDPOINT"
VALKEY_URL = "KRONLLM_VALKEY_URL"
# T5-04: lo que dura el registro de cada petición, si no se dice otra cosa.
KEEP_DAYS = 90
MAX_KEEP_DAYS = 3650
KNOWN = {
    DATA_DIR,
    MASTER_KEY_FILE,
    DATABASE_URL,
    PUBLIC_URL,
    PRIVATE_PROVIDERS,
    KEEP_REQUESTS,
    METRICS_TOKEN_FILE,
    OTLP_ENDPOINT,
    VALKEY_URL,
}
HOST = re.compile(r"[0-9a-z_-][0-9a-z._-]*|[0-9a-f:.]*:[0-9a-f:.]*")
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
    # Con la que se abre la consola, sin barra final. Sin ella, solo desde el propio equipo.
    public_url: str | None
    # ``servidor:puerto`` de la red propia a los que se puede llamar, también sin TLS (A-04).
    private_providers: frozenset[str]
    # T5-04: días que se guarda el registro de cada petición.
    keep_requests_days: int = KEEP_DAYS
    # T5-03: el archivo con el token que pide ``/metrics``. Sin él, no hay métricas.
    metrics_token_file: Path | None = None
    # T5-03: la dirección base del colector de trazas, sin ``/v1/traces``. Sin ella, no hay trazas.
    otlp_endpoint: str | None = None
    # T5-02: con varias réplicas de ``gateway``, dónde comparten ritmo y cortes. Puede llevar
    # contraseña, así que es un secreto.
    valkey_url: Secret[str] | None = None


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


def _public_url(value: str | None) -> str | None:
    if value is None:
        return None
    wrong = ConfigurationError(f"{PUBLIC_URL}: debe tener la forma https://servidor:puerto")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise wrong from None
    # Un comodín o un espacio acabaría en la lista de servidores admitidos.
    if parts.scheme not in {"https", "http"} or not host or not HOST.fullmatch(host):
        raise wrong
    if parts.path not in {"", "/"} or parts.query or parts.fragment or "@" in parts.netloc:
        raise wrong
    name = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{name}{f':{port}' if port else ''}"


def _private_providers(value: str) -> frozenset[str]:
    """Vacía es lo más estricto, así que se admite: ninguna red privada."""
    found = set()
    for number, entry in enumerate(filter(None, map(str.strip, value.split(","))), start=1):
        try:
            parts = urlsplit(f"//{entry}")
            host, port = parts.hostname or "", parts.port
        except ValueError:
            host, port = "", None
        if not HOST.fullmatch(host) or not port or parts.netloc != entry or "@" in entry:
            raise ConfigurationError(
                f"{PRIVATE_PROVIDERS}: el elemento {number} debe tener la forma servidor:puerto"
            )
        found.add(f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    return frozenset(found)


def _days(value: str | None) -> int:
    if value is None:
        return KEEP_DAYS
    if not value.isdecimal() or not 1 <= int(value) <= MAX_KEEP_DAYS:
        raise ConfigurationError(f"{KEEP_REQUESTS}: un número de días, de 1 a {MAX_KEEP_DAYS}")
    return int(value)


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
        public_url=_public_url(environment.get(PUBLIC_URL)),
        private_providers=_private_providers(environment.get(PRIVATE_PROVIDERS, "")),
        keep_requests_days=_days(environment.get(KEEP_REQUESTS)),
        metrics_token_file=_optional_path(METRICS_TOKEN_FILE, environment.get(METRICS_TOKEN_FILE)),
        otlp_endpoint=_otlp_endpoint(environment.get(OTLP_ENDPOINT)),
        valkey_url=_valkey_url(environment.get(VALKEY_URL)),
    )


def _valkey_url(value: str | None) -> Secret[str] | None:
    if value is None:
        return None
    # El mensaje no repite el valor: puede llevar la contraseña.
    wrong = ConfigurationError(
        f"{VALKEY_URL}: debe tener la forma redis://servidor:6379/0 o rediss://, con la"
        " contraseña si hace falta"
    )
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 (un puerto inválido lanza ValueError)
    except ValueError:
        raise wrong from None
    if parts.scheme not in {"redis", "rediss"} or not parts.hostname:
        raise wrong
    if parts.path not in {"", "/"} and not parts.path[1:].isdecimal():
        raise wrong
    return Secret(value)


def _otlp_endpoint(value: str | None) -> str | None:
    if value is None:
        return None
    wrong = ConfigurationError(
        f"{OTLP_ENDPOINT}: debe tener la forma http://servidor:4318, sin usuario ni parámetros"
    )
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 (un puerto inválido lanza ValueError)
    except ValueError:
        raise wrong from None
    if parts.scheme not in {"http", "https"} or not parts.hostname or "@" in parts.netloc:
        raise wrong
    if parts.query or parts.fragment:
        raise wrong
    return value.rstrip("/")


def _optional_path(name: str, value: str | None) -> Path | None:
    return None if value is None else _path(name, value)


def read_metrics_token(path: Path) -> Secret[str]:
    """El token de ``/metrics``: una línea, de 32 a 256 caracteres visibles."""
    wrong = ConfigurationError(
        f"{METRICS_TOKEN_FILE}: el archivo debe tener un token de {MIN_TOKEN} a {MAX_TOKEN}"
        " caracteres, sin espacios"
    )
    try:
        with path.open("rb") as file:
            data = file.read(MAX_TOKEN + 2)
    except OSError as error:
        raise ConfigurationError(f"{METRICS_TOKEN_FILE}: no se puede leer el archivo") from error
    try:
        token = data.decode("ascii").removesuffix("\n").removesuffix("\r")
    except UnicodeDecodeError:
        raise wrong from None
    if not MIN_TOKEN <= len(token) <= MAX_TOKEN or not all("!" <= c <= "~" for c in token):
        raise wrong
    return Secret(token)
