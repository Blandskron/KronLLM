"""Lo que se borra y cuándo (T5-04). Lo hace el ``worker``, una vez por hora.

| Dato | Se guarda |
|---|---|
| Registro de cada petición | ``KRONLLM_KEEP_REQUESTS_DAYS``, 90 días si no se dice |
| Avisos de consumo enviados o agotados | Lo mismo |
| Sesiones de la consola caducadas | Nada: se borran |
| Contadores de intentos caducados | Nada |
| Auditoría | Siempre: es la prueba de quién cambió qué (A-18) |

Nunca hay contenido de peticiones que borrar: no se guarda (ADR-12).
"""

from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db.models import Q, QuerySet
from django.utils import timezone

from access.models import AttemptCounter
from usage.models import BudgetAlert, RequestRecord

BATCH = 5000


def _in_batches(rows: QuerySet[Any]) -> int:
    """Por partes: un borrado enorme bloquearía la base mientras dura."""
    total = 0
    while ids := list(rows.values_list("pk", flat=True)[:BATCH]):
        total += rows.model.objects.across_organizations().filter(pk__in=ids).delete()[0]
    return total


def purge(now: datetime | None = None) -> dict[str, int]:
    """Borra lo que ha pasado su plazo. Devuelve cuánto de cada cosa."""
    now = now or timezone.now()
    keep = timedelta(days=settings.KRONLLM.keep_requests_days)
    finished = ~Q(sent_at=None) | Q(attempts__gte=5)
    return {
        "requests": _in_batches(
            RequestRecord.objects.across_organizations().filter(started_at__lt=now - keep)
        ),
        "alerts": _in_batches(
            BudgetAlert.objects.across_organizations().filter(finished, created_at__lt=now - keep)
        ),
        "sessions": Session.objects.filter(expire_date__lt=now).delete()[0],
        "attempts": AttemptCounter.objects.filter(expires_at__lt=now).delete()[0],
    }
