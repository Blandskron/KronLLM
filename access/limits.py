"""Límite de intentos para lo que se puede adivinar: contraseñas y el código de instalación."""

import math
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from access.models import AttemptCounter

PURGE = 100


@dataclass(frozen=True)
class Limit:
    name: str
    attempts: int
    window: timedelta


class TooManyAttempts(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("demasiados intentos; espera unos minutos")
        self.retry_after = retry_after


def _key(limit: Limit, subject: str) -> str:
    return sha256(f"{limit.name}\n{subject}".encode()).hexdigest()


def spend(limit: Limit, subject: str) -> None:
    """Gasta un intento, o lanza ``TooManyAttempts``.

    Se llama **antes** de comprobar nada y fuera de toda transacción: si lo demás se deshace, el
    intento sigue contado. Cada paso es una sentencia, así que vale con varios procesos.
    """
    now, key = timezone.now(), _key(limit, subject)
    counters = AttemptCounter.objects.filter(key=key)
    with transaction.atomic(durable=True):
        fresh = AttemptCounter(key=key, expires_at=now + limit.window)
        AttemptCounter.objects.bulk_create([fresh], ignore_conflicts=True)
        counters.filter(expires_at__lte=now).update(count=0, expires_at=now + limit.window)
        allowed = counters.filter(count__lt=limit.attempts).update(count=F("count") + 1)
        expires_at = counters.values_list("expires_at", flat=True).get()
    if not allowed:
        raise TooManyAttempts(max(1, math.ceil((expires_at - now).total_seconds())))
    _purge(key)


def reset(limit: Limit, subject: str) -> None:
    AttemptCounter.objects.filter(key=_key(limit, subject)).delete()


@transaction.atomic
def _purge(own: str) -> None:
    """Poco a poco, para que probar correos al azar no llene la tabla."""
    old = AttemptCounter.objects.filter(expires_at__lte=timezone.now()).exclude(key=own)
    # Lo que otro proceso esté borrando se deja: esperarse mutuamente sería un bloqueo.
    keys = old.select_for_update(skip_locked=True).values_list("key", flat=True)[:PURGE]
    AttemptCounter.objects.filter(key__in=list(keys)).delete()
