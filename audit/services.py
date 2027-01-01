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
    # Una persona con sesión en la consola (T2-10). Cuál, lo dice ``by`` en los detalles.
    CONSOLE = "console"
    # Una persona con un token de administración (T4-08). Cuál, lo dice ``by``.
    API = "api"
    # Nadie dijo quién. Mejor eso que atribuirlo a quien no fue.
    UNKNOWN = "unknown"


_actor: ContextVar[Actor] = ContextVar("actor", default=Actor.UNKNOWN)
# El identificador de la cuenta que actúa, cuando se sabe. Nunca su correo.
_person: ContextVar[str | None] = ContextVar("person", default=None)


@contextmanager
def acting(actor: Actor, person: str | None = None) -> Iterator[None]:
    """Lo que se cambie dentro lo hace ``actor``. Lo dice quien recibe la orden, no el servicio."""
    token, who = _actor.set(actor), _person.set(person)
    try:
        yield
    finally:
        _person.reset(who)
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
        details=details if (by := _person.get()) is None else {"by": by, **details},
    )


def events() -> Iterator[AuditEvent]:
    """De toda la instancia, del más antiguo al más reciente. Para quien controla el servidor."""
    return AuditEvent.objects.order_by("id").iterator()
