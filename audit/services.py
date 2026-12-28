"""Quién cambió qué, y cuándo. Los servicios lo anotan; nadie más escribe aquí."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from uuid import UUID

from django.db import transaction

from audit.models import AuditEvent


class Actor(StrEnum):
    # Quien ejecuta órdenes en el servidor. No se sabe qué persona es.
    TERMINAL = "terminal"
    # Quien crea al propietario desde el navegador: aún no hay ninguna cuenta.
    SETUP_CODE = "setup_code"
    # Nadie dijo quién. Mejor eso que atribuirlo a quien no fue.
    UNKNOWN = "unknown"


_actor: ContextVar[Actor] = ContextVar("actor", default=Actor.UNKNOWN)


@contextmanager
def acting(actor: Actor) -> Iterator[None]:
    """Lo que se cambie dentro lo hace ``actor``. Lo dice quien recibe la orden, no el servicio."""
    token = _actor.set(actor)
    try:
        yield
    finally:
        _actor.reset(token)


def record(
    action: str,
    target: str = "",
    *,
    organization_id: UUID | None = None,
    **details: str | int | Sequence[str] | None,
) -> None:
    """En la misma transacción que el cambio: o quedan los dos, o ninguno.

    ``details`` no lleva secretos, ni siquiera cifrados, ni correos.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("la auditoría se escribe en la transacción del cambio")
    AuditEvent.objects.create(
        actor=_actor.get(),
        action=action,
        target=target,
        organization_id=organization_id,
        details=details,
    )


def events() -> Iterator[AuditEvent]:
    """De toda la instancia, del más antiguo al más reciente. Para quien controla el servidor."""
    return AuditEvent.objects.order_by("id").iterator()
