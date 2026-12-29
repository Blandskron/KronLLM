"""Un solo proceso a la vez para un trabajo de la instancia (T5-01, ADR-16).

Una fila con arrendamiento: quien la tiene la renueva antes de que caduque. Si se cae, otro la
toma cuando caduca. Sin reloj compartido: cada proceso usa el de la base, por medio de su hora.
"""

from datetime import timedelta

from django.db import IntegrityError, close_old_connections, connections, transaction
from django.db.models import Q
from django.utils import timezone

from tenancy.models import Lease

TERM = timedelta(seconds=30)


def hold(name: str, holder: str, term: timedelta = TERM) -> bool:
    """Toma o renueva el trabajo ``name``. Dice si lo tiene ``holder``."""
    close_old_connections()
    now = timezone.now()
    free = Q(holder=holder) | Q(expires_at__lt=now)
    rows = Lease.objects.filter(name=name)
    if rows.filter(free).update(holder=holder, expires_at=now + term):
        return True
    try:
        with transaction.atomic():
            Lease.objects.create(name=name, holder=holder, expires_at=now + term)
    except IntegrityError:
        return False
    return True


def release(name: str, holder: str) -> None:
    """Al parar: otro lo toma sin esperar a que caduque."""
    Lease.objects.filter(name=name, holder=holder).delete()
    connections.close_all()
