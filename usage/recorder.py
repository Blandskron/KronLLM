"""Guarda el consumo sin hacer esperar a nadie: en memoria, y a la base por lotes (ADR-03)."""

import logging
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from threading import Condition, Thread
from uuid import UUID

from django.db import (
    InterfaceError,
    OperationalError,
    close_old_connections,
    connections,
    transaction,
)

from access.keys import Caller
from catalog.models import PriceVersion
from catalog.prices import in_force
from protocol.model import Usage
from usage.budgets import settle
from usage.cost import cost
from usage.models import RequestRecord

log = logging.getLogger("kronllm.usage")
# Unos pocos MB. A cien peticiones por segundo, minuto y medio con la base caída.
CAPACITY = 10_000
BATCH = 500
EVERY = 1.0
RETRY = 2.0
CLOSE = 5.0
# Ningún modelo se acerca. Un número absurdo del proveedor no cabría en la base, o rompería la suma.
MAX_TOKENS = 10**12


@dataclass
class Spent:
    """Lo que se va sabiendo de una petición. De quién es lo dice la clave (A-10)."""

    caller: Caller
    kind: str
    alias: str
    provider: str
    model: str
    stream: bool = False
    usage: Usage = field(default_factory=Usage)
    # Los enviados al proveedor, con reintentos y otros destinos (T3-02). Proveedor y modelo son
    # los del último.
    attempts: int = 0


@dataclass(frozen=True)
class Ended:
    request_id: UUID
    started_at: datetime
    status: int
    code: str
    duration_ms: float
    first_ms: float | None


def _tokens(count: int | None) -> int | None:
    return count if count is not None and count <= MAX_TOKENS else None


def _row(spent: Spent, ended: Ended) -> RequestRecord:
    usage = spent.usage
    return RequestRecord(
        id=ended.request_id,
        started_at=ended.started_at,
        organization_id=spent.caller.organization_id,
        project_id=spent.caller.project_id,
        api_key_id=spent.caller.key_id,
        kind=spent.kind,
        alias=spent.alias,
        provider=spent.provider,
        model=spent.model,
        attempts=spent.attempts,
        stream=spent.stream,
        status=ended.status,
        code=ended.code,
        duration_ms=round(ended.duration_ms),
        first_ms=None if ended.first_ms is None or not spent.stream else round(ended.first_ms),
        input_tokens=_tokens(usage.input),
        cache_read_tokens=_tokens(usage.cache_read),
        cache_write_tokens=_tokens(usage.cache_write),
        output_tokens=_tokens(usage.output),
        reasoning_tokens=_tokens(usage.reasoning),
    )


def priced(rows: Sequence[RequestRecord]) -> None:
    """El costo de cada una con el precio que valía al empezar (T4-04)."""
    sent = [row for row in rows if row.attempts != 0]
    for row in rows:
        if row.attempts == 0:
            # No llegó a ningún proveedor: nadie lo cobra.
            row.cost, row.cost_source = 0, "calculated"
    if not sent:
        return
    found = PriceVersion.objects.across_organizations().filter(
        organization_id__in={row.organization_id for row in sent},
        provider__in={row.provider for row in sent},
        model__in={row.model for row in sent},
    )
    versions: dict[tuple[object, str, str], list[PriceVersion]] = {}
    for item in found:
        key = (item.organization_id, item.provider, item.model)
        versions.setdefault(key, []).append(item)
    for row in sent:
        version = in_force(
            versions.get((row.organization_id, row.provider, row.model), []), row.started_at
        )
        if version is None:
            continue
        row.price = version
        row.cost = cost(
            version,
            row.kind,
            input=row.input_tokens,
            cache_read=row.cache_read_tokens,
            cache_write=row.cache_write_tokens,
            output=row.output_tokens,
        )
        if row.cost is not None:
            row.cost_source = "calculated"


def store(rows: Sequence[RequestRecord]) -> None:
    priced(rows)
    # Juntos: si falla, se repite todo y nada se liquida dos veces.
    with transaction.atomic():
        settle(rows)
        # Si un corte deja la duda de si se guardó, repetirlo no la cuenta dos veces.
        RequestRecord.objects.across_organizations().bulk_create(rows, ignore_conflicts=True)


class Recorder:
    """Un hilo escribe. Si la base falla, espera con lo pendiente en memoria."""

    def __init__(self) -> None:
        self._pending: deque[RequestRecord] = deque()
        self._changed = Condition()
        self._closing = False
        self._waiting = False
        self._thread = Thread(target=self._work, name="kronllm-usage", daemon=True)

    @property
    def full(self) -> bool:
        """No cabe más: aceptar otra petición sería gastar sin poder contarlo."""
        return len(self._pending) >= CAPACITY

    @property
    def pending(self) -> int:
        """Las que esperan a la base, para las métricas."""
        return len(self._pending)

    def start(self) -> None:
        self._thread.start()

    def add(self, spent: Spent, ended: Ended) -> None:
        with self._changed:
            self._pending.append(_row(spent, ended))

    def close(self) -> None:
        """Guarda lo pendiente. Si la base no responde, no retiene el apagado."""
        with self._changed:
            self._closing = True
            self._changed.notify()
        self._thread.join(CLOSE)
        if lost := len(self._pending):
            log.error("consumo perdido al apagar: %d peticiones", lost)

    def _work(self) -> None:
        wait, closing = EVERY, False
        while not closing:
            with self._changed:
                self._changed.wait_for(lambda: self._closing, wait)
                closing = self._closing
            wait = EVERY if self._flush() else RETRY
        connections.close_all()

    def _flush(self) -> bool:
        """Todo lo pendiente. Falso si la base no responde: se queda para después."""
        while True:
            with self._changed:
                rows = list(islice(self._pending, BATCH))
            if not rows:
                return True
            # Fuera de una petición de Django, nadie más descarta una conexión rota.
            close_old_connections()
            if not self._store(rows):
                return False
            with self._changed:
                for _ in rows:
                    self._pending.popleft()

    def _store(self, rows: Sequence[RequestRecord]) -> bool:
        try:
            store(rows)
        except OperationalError, InterfaceError:
            if not self._waiting:
                log.warning("la base no responde: el consumo espera en memoria")
            self._waiting = True
            return False
        except Exception as error:
            if len(rows) > 1:
                # Una fila imposible no debe llevarse a las demás ni parar las siguientes.
                return all(self._store([row]) for row in rows)
            log.error("consumo perdido de una petición: %s", type(error).__name__)
        self._waiting = False
        return True
