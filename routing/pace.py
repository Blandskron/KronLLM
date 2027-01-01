"""Ritmo y concurrencia por clave y por destino (T3-04).

El ritmo es un cubo de fichas: caben ``per_minute`` y se repone una cada ``60 / per_minute``
segundos, así que se puede gastar de golpe lo que se ahorró. La concurrencia cuenta lo que está en
curso, también un stream mientras dura. En memoria de este proceso; con varias réplicas,
``routing.shared`` los lleva a Valkey.
"""

import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass

# Si lo que falta es un hueco de concurrencia, no se sabe cuándo habrá: se pide volver en esto.
BUSY_WAIT = 1.0


@dataclass
class _Bucket:
    tokens: float
    at: float


class Pace:
    """``clock`` se cambia en las pruebas."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._buckets: dict[Hashable, _Bucket] = {}
        self._running: dict[Hashable, int] = {}

    def admit(self, who: Hashable, per_minute: int | None, at_once: int | None) -> float | None:
        """``None`` si entra, y entonces cuenta y ocupa; si no, cuántos segundos esperar."""
        if at_once is not None and self._running.get(who, 0) >= at_once:
            return BUSY_WAIT
        if per_minute is not None:
            now = self._clock()
            bucket = self._buckets.setdefault(who, _Bucket(float(per_minute), now))
            rate = per_minute / 60
            bucket.tokens = min(float(per_minute), bucket.tokens + (now - bucket.at) * rate)
            bucket.at = now
            if bucket.tokens < 1:
                return (1 - bucket.tokens) / rate
            bucket.tokens -= 1
        if at_once is not None:
            self._running[who] = self._running.get(who, 0) + 1
        return None

    def release(self, who: Hashable, at_once: int | None) -> None:
        """Lo que se ocupó al entrar, cuando termina. Sin límite de concurrencia, nada."""
        if at_once is None:
            return
        left = self._running.get(who, 0) - 1
        if left > 0:
            self._running[who] = left
        else:
            self._running.pop(who, None)
