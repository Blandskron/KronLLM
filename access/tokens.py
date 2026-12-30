"""Tokens de administración: con qué una persona usa la API de administración (T4-08, ADR-07).

El token es ``klat_<identificador>_<secreto>``, como las claves de API pero de otra familia, así
que una clave de aplicación nunca abre la API de administración. Del secreto solo se guarda la
huella; SHA-256 basta porque tiene 256 bits aleatorios (ADR-13). Es de una cuenta y no de una
organización: en cada petición vale lo que valga esa cuenta.
"""

import re
import secrets
import string
from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from access.models import AdminToken, User
from access.services import AccessError
from audit.services import record
from core.secret import Secret

ID_ALPHABET = string.digits + string.ascii_lowercase
ID_LENGTH = 12
SECRET_ALPHABET = string.digits + string.ascii_letters
SECRET_LENGTH = 43  # 62^43 > 2^256
TOKEN = re.compile(rf"klat_([0-9a-z]{{{ID_LENGTH}}})_[0-9A-Za-z]{{{SECRET_LENGTH}}}")
IDENTIFIER = re.compile(rf"(?:klat_)?([0-9a-z]{{{ID_LENGTH}}})")
MAX_NAME = 63
# Un token que se olvida en un guion deja de valer solo.
LIFETIMES = (7, 30, 90)
# Basta para saber si se sigue usando, sin escribir en cada petición.
USE_EVERY = timedelta(minutes=1)


def _hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _random(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


def create_token(user: User, name: str, days: int = 30) -> tuple[AdminToken, Secret[str]]:
    """El token se devuelve una vez y no se puede recuperar. Caduca a los ``days`` días."""
    if name != name.strip() or not name.isprintable() or not 0 < len(name) <= MAX_NAME:
        raise AccessError(f"el nombre lleva entre 1 y {MAX_NAME} caracteres visibles")
    if days not in LIFETIMES:
        raise AccessError(f"caduca a los {', '.join(map(str, LIFETIMES))} días")
    if not user.is_active or user._state.adding:
        raise AccessError("esa cuenta no puede tener tokens")
    identifier = _random(ID_ALPHABET, ID_LENGTH)
    token = f"klat_{identifier}_{_random(SECRET_ALPHABET, SECRET_LENGTH)}"
    with transaction.atomic():
        row = AdminToken.objects.create(
            user=user,
            name=name,
            identifier=identifier,
            hash=_hash(token),
            expires_at=timezone.now() + timedelta(days=days),
        )
        record("admin_token.create", str(row), user=str(user.pk), name=name, days=days)
    return row, Secret(token)


def list_tokens(user: User) -> QuerySet[AdminToken]:
    return AdminToken.objects.filter(user=user).order_by("-created_at")


def revoke_token(user: User, text: str) -> AdminToken:
    """Solo los propios. Con su identificador o con el token entero, que es lo que se tiene cuando
    se filtra uno."""
    match = IDENTIFIER.fullmatch(text) or TOKEN.fullmatch(text)
    rows = list_tokens(user)
    rows = rows.filter(identifier=match[1]) if match else rows.none()
    with transaction.atomic():
        # Repetirlo conserva la primera fecha.
        revoked = rows.filter(revoked_at=None).update(revoked_at=timezone.now())
        if (row := rows.first()) is None:
            raise AccessError("no tienes ningún token con ese identificador")
        if revoked:
            record("admin_token.revoke", str(row), user=str(user.pk), name=row.name)
    return row


def authenticate(text: str) -> User | None:
    """La cuenta del token, si está activa y el token vale. Lo demás, nadie, sin decir por qué."""
    match = TOKEN.fullmatch(text)
    if match is None:
        return None
    row = AdminToken.objects.select_related("user").filter(identifier=match[1]).first()
    if row is None or not compare_digest(row.hash, _hash(text)):
        return None
    now = timezone.now()
    if row.revoked_at is not None or row.expires_at <= now or not row.user.is_active:
        return None
    if row.used_at is None or row.used_at <= now - USE_EVERY:
        AdminToken.objects.filter(pk=row.pk).update(used_at=now)
    return row.user
