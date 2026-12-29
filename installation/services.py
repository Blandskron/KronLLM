"""Nace un solo propietario, y solo si lo pide quien controla el servidor (A-13)."""

import secrets
from datetime import datetime, timedelta
from hashlib import sha256

from django.conf import settings
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Q
from django.utils import timezone

from access.limits import Limit, reset, spend
from access.models import User
from access.services import NewUser, create_owner
from audit.services import Actor, acting, record
from catalog import services as catalog
from catalog.webhooks import renew_webhooks
from core import master_key
from core.master_key import MasterKeyMissing
from installation.models import Installation

CODE_LIFETIME = timedelta(minutes=30)
# 28 caracteres de 32 posibles: 140 bits. Sin I, L, O ni U, que se confunden.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 28
# Uno para toda la instancia: por dirección se esquivaría cambiando de dirección.
CODE_LIMIT = Limit("installation.code", 10, timedelta(minutes=15))
INSTANCE = "instance"


class InstallationError(Exception):
    """Su texto se puede enseñar a quien lo provoca."""


class AlreadyInstalled(InstallationError):
    def __init__(self) -> None:
        super().__init__("esta instancia ya tiene propietario")


class InvalidCode(InstallationError):
    """Lo mismo para un código erróneo, caducado, sustituido o ya usado."""

    def __init__(self) -> None:
        super().__init__("el código no es válido o ha caducado")


def is_installed() -> bool:
    return Installation.objects.get().completed_at is not None


def is_migrated() -> bool:
    executor = MigrationExecutor(connection)
    return not executor.migration_plan(executor.loader.graph.leaf_nodes())


def prepare() -> None:
    """Tras migrar, asegura la clave maestra. Solo la crea si aún no hay nada que perder."""
    try:
        master_key.load(settings.KRONLLM)
    except MasterKeyMissing:
        if not may_create_key():
            raise
        with transaction.atomic():
            record("master_key.create", master_key.create(settings.KRONLLM).current.id)


def may_create_key() -> bool:
    """Solo si aún no hay nada que perder: otra clave escondería que falta la buena."""
    something = is_installed() or catalog.has_credentials()
    return not (settings.KRONLLM.master_key_is_external or something)


def rotate_master_key() -> bool:
    """Cambia la clave maestra y vuelve a cifrar todo. Si se corta, repetirlo la termina.

    Devuelve si retiró la anterior; una clave externa la quita quien la gestiona.
    """
    with transaction.atomic(durable=True):
        catalog.lock()
        # Con más de una, ya hay una rotación empezada: otra clave nueva no la terminaría.
        current = master_key.load(settings.KRONLLM)
        if alone := len(current.keys) == 1:
            current = master_key.rotate(settings.KRONLLM)
        renewed = catalog.renew_credentials() + renew_webhooks()
        if alone or renewed:
            record("master_key.rotate", current.current.id, credentials=renewed)
    if settings.KRONLLM.master_key_is_external:
        return False
    # Aparte y después: hasta que la base no confirma, la anterior hace falta.
    with transaction.atomic(durable=True):
        catalog.lock()
        if catalog.renew_credentials() + renew_webhooks():
            raise InstallationError("queda algo cifrado con la clave anterior: repite la orden")
        _, *old = master_key.load(settings.KRONLLM).keys
        for key in old:
            master_key.retire(settings.KRONLLM, key.id)
            record("master_key.retire", key.id)
    return True


# --- Código de instalación


def _hash(code: str) -> str:
    """Acepta minúsculas, espacios y las letras que se confunden con cifras.

    SHA-256 basta: el código es aleatorio y tiene 140 bits (ADR-13).
    """
    text = "".join(character for character in code.upper() if character.isalnum())
    return sha256(text.translate(str.maketrans("OIL", "011")).encode()).hexdigest()


def issue_code() -> tuple[str, datetime]:
    """Un código nuevo, que anula el anterior. Solo se ofrece en la terminal."""
    characters = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    code = "-".join(characters[i : i + 4] for i in range(0, CODE_LENGTH, 4))
    expires_at = timezone.now() + CODE_LIFETIME
    pending = Installation.objects.filter(completed_at=None)
    with transaction.atomic():
        if not pending.update(code_hash=_hash(code), code_expires_at=expires_at):
            raise AlreadyInstalled
        record("setup_code.issue")
    reset(CODE_LIMIT, INSTANCE)
    return code, expires_at


# --- Propietario


def install_with_code(code: str, owner: NewUser) -> User:
    """Desde el navegador, donde solo el código demuestra que se controla el servidor."""
    # Antes de gastar un intento: una contraseña corta no debe agotarlos.
    owner.validate()
    spend(CODE_LIMIT, INSTANCE)
    try:
        with acting(Actor.SETUP_CODE):
            return _install(owner, Q(code_hash=_hash(code), code_expires_at__gt=timezone.now()))
    except AlreadyInstalled:
        raise InvalidCode from None


def install_from_terminal(owner: NewUser) -> User:
    owner.validate()
    return _install(owner, Q())


def _install(owner: NewUser, condition: Q) -> User:
    # Sin ella no se abriría lo que se cifre después: se detecta antes de que haya algo.
    master_key.load(settings.KRONLLM)
    with transaction.atomic(durable=True):
        # Una sola sentencia comprueba el código, lo gasta y decide quién gana.
        won = Installation.objects.filter(condition, completed_at=None).update(
            completed_at=timezone.now(), code_hash="", code_expires_at=None
        )
        if not won:
            raise AlreadyInstalled
        user = create_owner(owner)
        record("owner.create", str(user.pk))
        return user
