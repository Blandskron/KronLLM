"""Claves de API: con qué entra una aplicación y qué alias puede usar (A-03, A-08).

La clave es ``kllm_<identificador>_<secreto>``. El identificador es público: sirve para buscarla,
enseñarla en una lista y revocarla. Del secreto solo se guarda la huella; SHA-256 basta porque
tiene 256 bits aleatorios (ADR-13).
"""

import re
import secrets
import string
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from access.models import ApiKey
from access.policy import Rules, all_rules
from access.services import AccessError
from audit.services import record
from core.boundary import Boundary
from core.secret import Secret
from tenancy.models import Organization, Project
from tenancy.services import default_project

ID_ALPHABET = string.digits + string.ascii_lowercase
ID_LENGTH = 12
SECRET_ALPHABET = string.digits + string.ascii_letters
SECRET_LENGTH = 43  # 62^43 > 2^256
KEY = re.compile(rf"kllm_([0-9a-z]{{{ID_LENGTH}}})_[0-9A-Za-z]{{{SECRET_LENGTH}}}")
IDENTIFIER = re.compile(rf"(?:kllm_)?([0-9a-z]{{{ID_LENGTH}}})")
MAX_NAME = 63
MAX_LIFETIME = timedelta(days=3650)
# Más que esto es lo mismo que no limitar.
MAX_PACE = 100_000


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
    local_only: bool = False,
    per_minute: int | None = None,
    at_once: int | None = None,
    project: Project | None = None,
) -> tuple[ApiKey, Secret[str]]:
    """La clave se devuelve una vez y no se puede recuperar.

    Sin ``aliases`` vale para todos, también los futuros. Quien llama comprueba que existan; uno que
    no exista no da permiso para nada. El nombre es el de la aplicación y se puede repetir: para
    cambiar de clave sin cortes hacen falta dos a la vez. Con ``local_only``, ningún alias la lleva
    a un proveedor externo (ADR-10). ``per_minute`` y ``at_once`` limitan su ritmo (T3-04).
    """
    if name != name.strip() or not name.isprintable() or not 0 < len(name) <= MAX_NAME:
        raise AccessError(f"el nombre lleva entre 1 y {MAX_NAME} caracteres visibles")
    if aliases is not None and not aliases:
        raise AccessError("una clave limitada necesita al menos un alias")
    for limit, text in ((per_minute, "por minuto"), (at_once, "a la vez")):
        if limit is not None and not 0 < limit <= MAX_PACE:
            raise AccessError(f"las peticiones {text} van de 1 a {MAX_PACE}")
    if project is not None and project.organization_id != organization.pk:
        raise AccessError("ese proyecto es de otra organización")
    if lifetime is not None and not timedelta() < lifetime <= MAX_LIFETIME:
        raise AccessError(f"una clave dura entre 1 y {MAX_LIFETIME.days} días")
    identifier = _random(ID_ALPHABET, ID_LENGTH)
    key = f"kllm_{identifier}_{_random(SECRET_ALPHABET, SECRET_LENGTH)}"
    with transaction.atomic():
        row = ApiKey.objects.create(
            organization=organization,
            project=project or default_project(organization),
            name=name,
            identifier=identifier,
            hash=_hash(key),
            aliases=None if aliases is None else sorted(set(aliases)),
            local_only=local_only,
            per_minute=per_minute,
            at_once=at_once,
            expires_at=None if lifetime is None else timezone.now() + lifetime,
        )
        record(
            "api_key.create",
            str(row),
            organization_id=organization.pk,
            name=name,
            project=row.project.slug,
            aliases=row.aliases,
            local_only=int(local_only),
            per_minute=per_minute,
            at_once=at_once,
            expires_at=None if row.expires_at is None else row.expires_at.isoformat(),
        )
    return row, Secret(key)


def list_keys(organization: Organization) -> QuerySet[ApiKey]:
    return (
        ApiKey.objects.in_organization(organization)
        .select_related("project")
        .order_by("created_at")
    )


def find_key(organization: Organization, text: str) -> ApiKey:
    """Con su identificador o con la clave entera, como al revocarla."""
    match = IDENTIFIER.fullmatch(text) or KEY.fullmatch(text)
    rows = ApiKey.objects.in_organization(organization)
    if match is None or (row := rows.filter(identifier=match[1]).first()) is None:
        raise AccessError("no hay ninguna clave con ese identificador: míralos con «keys list»")
    return row


def revoke_key(organization: Organization, text: str) -> ApiKey:
    """Con su identificador o con la clave entera, que es lo que se tiene cuando se filtra una."""
    match = IDENTIFIER.fullmatch(text) or KEY.fullmatch(text)
    rows = ApiKey.objects.in_organization(organization)
    rows = rows.filter(identifier=match[1]) if match else rows.none()
    with transaction.atomic():
        # Repetirlo conserva la primera fecha.
        revoked = rows.filter(revoked_at=None).update(revoked_at=timezone.now())
        if (row := rows.first()) is None:
            raise AccessError("no hay ninguna clave con ese identificador: míralos con «keys list»")
        if revoked:
            record("api_key.revoke", str(row), organization_id=organization.pk, name=row.name)
    return row


# --- Comprobar


@dataclass(frozen=True)
class Caller:
    """Quién llama y qué puede usar. Sale de la clave, nunca de la petición."""

    key_id: UUID
    organization_id: UUID
    project_id: UUID
    # La parte pública, para el registro.
    key: str
    # ``None`` es todos.
    aliases: frozenset[str] | None
    # Solo proveedores de la red propia (ADR-10).
    local_only: bool = False
    # T3-04: ``None`` es sin límite.
    per_minute: int | None = None
    at_once: int | None = None
    # T4-07: lo que permiten la organización y el proyecto. ``None`` es todos y sin tope.
    targets: frozenset[str] | None = None
    max_output_tokens: int | None = None

    def may_use(self, alias: str, boundary: Boundary, target: str | None = None) -> bool:
        """La única decisión de permiso. Vale igual para usar un alias y para listarlo.

        ``boundary`` y ``target`` («proveedor/modelo») son los del destino de ese alias, y se
        miran en cada uno (A-08, A-11, A-21).
        """
        if self.local_only and boundary != Boundary.LOCAL:
            return False
        if self.targets is not None and target not in self.targets:
            return False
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
    policies = all_rules()

    def ruled(row: ApiKey) -> Rules:
        found = policies.get((row.organization_id, row.project_id))
        return found or policies.get((row.organization_id, None)) or Rules()

    return Keys(
        {
            row.identifier: _Known(
                row.hash,
                row.expires_at,
                Caller(
                    row.pk,
                    row.organization_id,
                    row.project_id,
                    str(row),
                    None if row.aliases is None else frozenset(row.aliases),
                    row.local_only or ruled(row).local_only,
                    row.per_minute,
                    row.at_once,
                    ruled(row).allowed,
                    ruled(row).max_output_tokens,
                ),
            )
            for row in rows
        }
    )
