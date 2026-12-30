"""Cortes por destino (T3-03): tras varios fallos seguidos, se deja de enviarle por un tiempo.

Docs: docs/arquitectura.md#cortes. Dos clases de fallo, contadas por separado: disponibilidad (sin
conexión, 5xx, tiempos agotados) y calidad (un 200 vacío, con final ``failed`` o que no da el JSON
pedido). Un rechazo, un 400, un final por longitud o una cancelación no cuentan.

Una sola clave no abre un corte para las demás: si todos los fallos seguidos vienen de una, el corte
es solo suyo. En memoria de este proceso; con varias réplicas, ``routing.shared`` los lleva
a Valkey.
"""

import json
import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from enum import StrEnum

from protocol.failure import Kind
from protocol.model import JsonFormat, Refusal, Response, Stop, Text, ToolCall

# Fallos seguidos que abren un corte, y cuánto dura antes de dejar pasar una prueba.
THRESHOLD = 5
PAUSE = 30.0


class Health(StrEnum):
    AVAILABILITY = "availability"
    QUALITY = "quality"


# Los que cuentan para la disponibilidad: sin conexión, 5xx y tiempos agotados o cortes.
UNAVAILABLE = frozenset({Kind.NOT_CONNECTED, Kind.OVERLOADED, Kind.SERVER, Kind.UNCERTAIN})


@dataclass
class _Streak:
    count: int = 0
    keys: set[Hashable] = field(default_factory=set)


@dataclass
class _State:
    streaks: dict[Health, _Streak] = field(default_factory=dict)
    # Hasta cuándo está abierto para todos, y para cada clave.
    until: float = 0.0
    until_for: dict[Hashable, float] = field(default_factory=dict)
    # Una sola prueba a la vez cuando acaba la pausa: desde cuándo está en marcha. Si no dice
    # nada en otra pausa entera, por ejemplo porque se canceló, se deja pasar otra.
    probing: float | None = None


class Breakers:
    """Uno por destino. ``clock`` se cambia en las pruebas."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._states: dict[Hashable, _State] = {}

    def closed_for(self, destination: Hashable, key: Hashable) -> bool:
        """Si se le puede enviar ahora. Al acabar la pausa, deja pasar una prueba."""
        state = self._states.get(destination)
        if state is None:
            return True
        now = self._clock()
        until = max(state.until, state.until_for.get(key, 0.0))
        if until == 0.0:
            return True
        if now < until:
            return False
        if state.probing is not None and now - state.probing < PAUSE:
            return False
        state.probing = now
        return True

    def wait(self, destination: Hashable, key: Hashable) -> float:
        """Segundos hasta que vuelva a dejar pasar una prueba."""
        state = self._states.get(destination)
        if state is None:
            return 0.0
        until = max(state.until, state.until_for.get(key, 0.0))
        return max(0.0, until - self._clock())

    def succeeded(self, destination: Hashable, key: Hashable, health: Health) -> None:
        state = self._states.get(destination)
        if state is None:
            return
        state.streaks.pop(health, None)
        state.probing = None
        # Una respuesta buena cierra el corte de todos y el de esa clave.
        state.until = 0.0
        state.until_for.pop(key, None)
        if not state.streaks and not state.until_for:
            del self._states[destination]

    def failed(self, destination: Hashable, key: Hashable, health: Health) -> None:
        state = self._states.setdefault(destination, _State())
        streak = state.streaks.setdefault(health, _Streak())
        streak.count += 1
        streak.keys.add(key)
        probe_failed, state.probing = state.probing is not None, None
        if streak.count < THRESHOLD and not probe_failed:
            return
        until = self._clock() + PAUSE
        # Si falla la prueba de un corte de todos, vuelve a ser de todos.
        if len(streak.keys) > 1 or (probe_failed and state.until > 0):
            state.until = until
        else:
            state.until_for[key] = until
        state.streaks.pop(health, None)


def useful(response: Response, wanted: JsonFormat | None) -> bool:
    """Si una respuesta con 200 sirve: no vacía, sin final ``failed`` y, si se pidió JSON, un
    objeto con los campos que el esquema exige. Solo esa parte del esquema: sin dependencias."""
    if response.stop is Stop.FAILED:
        return False
    text = "".join(block.text for block in response.content if isinstance(block, Text))
    calls = any(isinstance(block, ToolCall) for block in response.content)
    if not text.strip() and not calls:
        return response.stop in {Stop.LENGTH, Stop.REFUSED} or any(
            isinstance(block, Refusal) for block in response.content
        )
    if wanted is None or calls:
        return True
    try:
        found = json.loads(text)
    except ValueError:
        return False
    if not isinstance(found, dict):
        return False
    required = (wanted.schema or {}).get("required", [])
    return not isinstance(required, list) or all(name in found for name in required)
