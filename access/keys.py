"""Claves de API: con qué entra una aplicación y qué alias puede usar (A-03, A-08).

La clave es ``kllm_<identificador>_<secreto>``. El identificador es público: sirve para buscarla,
enseñarla en una lista y revocarla. Del secreto solo se guarda la huella; SHA-256 basta porque
tiene 256 bits aleatorios (ADR-13).
"""

import re
import secrets
import string
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from threading import Lock
from uuid import UUID

from django.db import DatabaseError, close_old_connections
from django.db.models import Q, QuerySet
from django.utils import timezone

from access.models import ApiKey
from access.services import AccessError
from core.secret import Secret
from tenancy.models import Organization
from tenancy.services import default_project

ID_ALPHABET = string.digits + string.ascii_lowercase
ID_LENGTH = 12
SECRET_ALPHABET = string.digits + string.ascii_letters
SECRET_LENGTH = 43  # 62^43 > 2^256
KEY = re.compile(rf"kllm_([0-9a-z]{{{ID_LENGTH}}})_[0-9A-Za-z]{{{SECRET_LENGTH}}}")
IDENTIFIER = re.compile(rf"(?:kllm_)?([0-9a-z]{{{ID_LENGTH}}})")
MAX_NAME = 63
MAX_LIFETIME = timedelta(days=3650)
# Con lo que tarde la consulta, revocar surte efecto muy por debajo de los 5 segundos prometidos.
REFRESH = 2.0


def _hash(key: str) -> str:
    return sha256(key.encode()).hexdigest()


def _random(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


# --- Administrar


def create_key(
    organization: Organization,
    name: str,
    *,
    aliases: Collection[str] | None = None,
    lifetime: timedelta | None = None,
) -> tuple[ApiKey, Secret[str]]:
    """La clave se devuelve una vez y no se puede recuperar.

    Sin ``aliases`` vale para todos, también los futuros. Quien llama comprueba que existan; uno que
    no exista no da permiso para nada. El nombre es el de la aplicación y se puede repetir: para
    cambiar de clave sin cortes hacen falta dos a la vez.
    """
    if name != name.strip() or not name.isprintable() or not 0 < len(name) <= MAX_NAME:
        raise AccessError(f"el nombre lleva entre 1 y {MAX_NAME} caracteres visibles")
    if aliases is not None and not aliases:
        raise AccessError("una clave limitada necesita al menos un alias")
    if lifetime is not None and not timedelta() < lifetime <= MAX_LIFETIME:
        raise AccessError(f"una clave dura entre 1 y {MAX_LIFETIME.days} días")
    identifier = _random(ID_ALPHABET, ID_LENGTH)
    key = f"kllm_{identifier}_{_random(SECRET_ALPHABET, SECRET_LENGTH)}"
    row = ApiKey.objects.create(
        organization=organization,
        project=default_project(organization),
        name=name,
        identifier=identifier,
        hash=_hash(key),
        aliases=None if aliases is None else sorted(set(aliases)),
        expires_at=None if lifetime is None else timezone.now() + lifetime,
    )
    return row, Secret(key)


def list_keys(organization: Organization) -> QuerySet[ApiKey]:
    return ApiKey.objects.in_organization(organization).order_by("created_at")


def revoke_key(organization: Organization, text: str) -> ApiKey:
    """Con su identificador o con la clave entera, que es lo que se tiene cuando se filtra una."""
    match = IDENTIFIER.fullmatch(text) or KEY.fullmatch(text)
    rows = ApiKey.objects.in_organization(organization)
    rows = rows.filter(identifier=match[1]) if match else rows.none()
    # Repetirlo conserva la primera fecha.
    rows.filter(revoked_at=None).update(revoked_at=timezone.now())
    if (row := rows.first()) is None:
        raise AccessError("no hay ninguna clave con ese identificador: míralos con «keys list»")
    return row


# --- Comprobar


@dataclass(frozen=True)
class Caller:
    """Quién llama y qué puede usar. Sale de la clave, nunca de la petición."""

    key_id: UUID
    organization_id: UUID
    project_id: UUID
    # ``None`` es todos.
    aliases: frozenset[str] | None

    def may_use(self, alias: str) -> bool:
        """La única decisión de permiso. Vale igual para usar un alias y para listarlo."""
        return self.aliases is None or alias in self.aliases


@dataclass(frozen=True)
class _Known:
    hash: str
    expires_at: datetime | None
    caller: Caller


class Keys:
    """Las claves vigentes en un momento. Inmutable: comprobar una no toca la base."""

    def __init__(self, known: Mapping[str, _Known]) -> None:
        self._known = known

    def find(self, text: str) -> Caller | None:
        """Una clave mala no explica por qué lo es: desconocida, revocada y caducada son iguales."""
        if (match := KEY.fullmatch(text)) is None:
            return None
        known = self._known.get(match[1])
        if known is None or not compare_digest(known.hash, _hash(text)):
            return None
        # Se mira en cada petición: caduca a su hora, no al releer.
        if known.expires_at is not None and known.expires_at <= timezone.now():
            return None
        return known.caller


def load_keys() -> Keys:
    """De todas las organizaciones: es la clave la que dice de cuál viene la petición."""
    alive = Q(expires_at=None) | Q(expires_at__gt=timezone.now())
    rows = ApiKey.objects.across_organizations().filter(alive, revoked_at=None)
    return Keys(
        {
            row.identifier: _Known(
                row.hash,
                row.expires_at,
                Caller(
                    row.pk,
                    row.organization_id,
                    row.project_id,
                    None if row.aliases is None else frozenset(row.aliases),
                ),
            )
            for row in rows
        }
    )


class LiveKeys:
    """Las claves, releídas cada ``REFRESH`` segundos. Una por proceso; admite varios hilos.

    Consulta la base si toca releer: desde código asíncrono se llama en un hilo.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._keys: Keys | None = None
        self._read_at = 0.0

    def _fresh(self) -> Keys | None:
        return self._keys if time.monotonic() - self._read_at < REFRESH else None

    def get(self) -> Keys:
        if (keys := self._fresh()) is not None:
            return keys
        # Los demás esperan: responder con las viejas mientras tanto alargaría una revocación.
        with self._lock:
            if (keys := self._fresh()) is not None:
                return keys
            # Desde antes de consultar: lo revocado durante la consulta puede no verse.
            started = time.monotonic()
            # Fuera de una petición de Django, nadie más descarta una conexión rota.
            close_old_connections()
            try:
                self._keys = load_keys()
            except DatabaseError:
                # Sin base se sigue con las últimas: tampoco hay dónde revocar una.
                if self._keys is None:
                    raise
            self._read_at = started
            return self._keys
