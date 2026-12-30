"""Dónde viven el ritmo, la concurrencia y los cortes: en este proceso o en Valkey (T5-02).

El servidor solo habla con ``Coordinator``. ``Local`` envuelve los de siempre (T3-03, T3-04).
``Distributed`` comparte lo mismo entre réplicas y se comporta igual.

Si Valkey no responde, el ritmo no deja pasar: aplicarlo por réplica sería multiplicarlo en
silencio (ADR-04). Los cortes, en cambio, dejan pasar y no cuentan: son una ayuda, no un límite.
"""

import asyncio
import logging
import time
from collections.abc import Hashable
from typing import Protocol

from core.valkey import Valkey, ValkeyError
from routing.breaker import PAUSE, THRESHOLD, Breakers, Health
from routing.pace import BUSY_WAIT, Pace

log = logging.getLogger("kronllm.shared")
# Un aviso por minuto como mucho, si Valkey no responde.
QUIET = 60.0


class Unavailable(Exception):
    """No se puede saber si una petición cabe en su ritmo: no se envía."""


class Coordinator(Protocol):
    async def admit(
        self, who: Hashable, per_minute: int | None, at_once: int | None, holder: str
    ) -> float | None:
        """``None`` si entra y ocupa su hueco; si no, cuántos segundos esperar."""
        ...

    async def release(self, who: Hashable, at_once: int | None, holder: str) -> None: ...

    async def closed_for(self, destination: Hashable, key: Hashable) -> bool: ...

    async def wait(self, destination: Hashable, key: Hashable) -> float: ...

    async def succeeded(self, destination: Hashable, key: Hashable, health: Health) -> None: ...

    async def failed(self, destination: Hashable, key: Hashable, health: Health) -> None: ...

    async def aclose(self) -> None: ...


class Local:
    """En memoria de este proceso. Nada aquí espera: no se puede cortar a medias."""

    def __init__(self, pace: Pace | None = None, breakers: Breakers | None = None) -> None:
        self.pace = pace or Pace()
        self.breakers = breakers or Breakers()

    async def admit(
        self, who: Hashable, per_minute: int | None, at_once: int | None, holder: str
    ) -> float | None:
        return self.pace.admit(who, per_minute, at_once)

    async def release(self, who: Hashable, at_once: int | None, holder: str) -> None:
        self.pace.release(who, at_once)

    async def closed_for(self, destination: Hashable, key: Hashable) -> bool:
        return self.breakers.closed_for(destination, key)

    async def wait(self, destination: Hashable, key: Hashable) -> float:
        return self.breakers.wait(destination, key)

    async def succeeded(self, destination: Hashable, key: Hashable, health: Health) -> None:
        self.breakers.succeeded(destination, key, health)

    async def failed(self, destination: Hashable, key: Hashable, health: Health) -> None:
        self.breakers.failed(destination, key, health)

    async def aclose(self) -> None:
        pass


class Distributed:
    """En Valkey. ``lease`` es lo más que puede durar una petición: si una réplica muere con
    huecos ocupados, se liberan solos al cumplirse."""

    def __init__(self, valkey: Valkey, lease: float) -> None:
        self._valkey = valkey
        self._lease = lease
        self._warned = 0.0

    def _warn(self, what: str, error: ValkeyError) -> None:
        if time.monotonic() - self._warned > QUIET:
            self._warned = time.monotonic()
            log.warning("Valkey no responde (%s): %s", what, error)

    async def admit(
        self, who: Hashable, per_minute: int | None, at_once: int | None, holder: str
    ) -> float | None:
        if per_minute is None and at_once is None:
            return None
        try:
            return await self._valkey.admit(
                who, per_minute, at_once, holder, self._lease, BUSY_WAIT
            )
        except ValkeyError as error:
            self._warn("ritmo", error)
            raise Unavailable from None

    async def release(self, who: Hashable, at_once: int | None, holder: str) -> None:
        if at_once is None:
            return
        try:
            # Que se corte la petición no debe dejar el hueco ocupado hasta que caduque.
            await asyncio.shield(self._valkey.release(who, holder))
        except ValkeyError as error:
            self._warn("liberar", error)

    async def closed_for(self, destination: Hashable, key: Hashable) -> bool:
        try:
            return await self._valkey.closed_for(destination, key, PAUSE)
        except ValkeyError as error:
            self._warn("cortes", error)
            return True

    async def wait(self, destination: Hashable, key: Hashable) -> float:
        try:
            return await self._valkey.wait(destination, key)
        except ValkeyError as error:
            self._warn("cortes", error)
            return 0.0

    async def succeeded(self, destination: Hashable, key: Hashable, health: Health) -> None:
        try:
            await self._valkey.succeeded(destination, key, health.value)
        except ValkeyError as error:
            self._warn("cortes", error)

    async def failed(self, destination: Hashable, key: Hashable, health: Health) -> None:
        try:
            await self._valkey.failed(destination, key, health.value, THRESHOLD, PAUSE)
        except ValkeyError as error:
            self._warn("cortes", error)

    async def aclose(self) -> None:
        await self._valkey.aclose()
