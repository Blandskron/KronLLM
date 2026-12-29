"""Qué hacer tras un fallo del proveedor: repetir, probar otro destino o rendirse (T3-02).

La tabla es la de docs/arquitectura.md#qué-se-reintenta. Solo se repite lo que con seguridad no se
cobró; lo dudoso, solo si el alias lo permite (ADR-09).
"""

import random
from collections.abc import Callable
from dataclasses import dataclass

from protocol.failure import Kind

# Reintentos por petición, sumando los del mismo destino y los de otros.
MOST_RETRIES = 2
FIRST_WAIT = 0.5
LONGEST_WAIT = 8.0


@dataclass(frozen=True)
class Rule:
    same: bool  # repetir en el mismo destino
    other: bool  # probar el siguiente
    alert: bool = False  # lo arregla quien administra: se avisa en el registro


RULES = {
    # No se envió nada.
    Kind.NOT_CONNECTED: Rule(same=True, other=True),
    Kind.BLOCKED: Rule(same=False, other=True),
    # Momentáneo: esperar sirve.
    Kind.RATE_LIMITED: Rule(same=True, other=True),
    Kind.OVERLOADED: Rule(same=True, other=True),
    # Esperar no lo arregla, otro destino sí.
    Kind.QUOTA: Rule(same=False, other=True, alert=True),
    Kind.CREDENTIAL: Rule(same=False, other=True, alert=True),
    Kind.NOT_FOUND: Rule(same=False, other=True, alert=True),
    # Respondió con un error: otro destino, una vez.
    Kind.SERVER: Rule(same=False, other=True),
    # Repetirla dará lo mismo en cualquier sitio.
    Kind.REJECTED: Rule(same=False, other=False),
    Kind.FORMAT: Rule(same=False, other=False),
    # Pudo cobrarse: depende del alias.
    Kind.UNCERTAIN: Rule(same=False, other=False),
}


@dataclass
class Tally:
    """Lo que lleva una petición: cuántos reintentos, cuántos en el destino de ahora y si ya
    cambió una vez por un 500."""

    retries: int = 0
    here: int = 0
    after_server: bool = False


def next_step(
    kind: Kind,
    tally: Tally,
    *,
    more_destinations: bool,
    uncertain_allowed: bool,
    can_wait: bool,
) -> str | None:
    """``"same"``, ``"other"`` o ``None``. Anota en ``tally`` lo que decide.

    ``can_wait`` es si la espera para repetir cabe en el plazo: si no, se prueba otro destino.
    """
    if tally.retries >= MOST_RETRIES:
        return None
    rule = RULES[kind]
    other = rule.other or (kind is Kind.UNCERTAIN and uncertain_allowed)
    if kind is Kind.SERVER and tally.after_server:
        other = False
    # Con otro destino esperando, el mismo se repite una vez: los dos reintentos no se gastan en
    # uno que no responde.
    if rule.same and can_wait and (tally.here == 0 or not (other and more_destinations)):
        step = "same"
        tally.here += 1
    elif other and more_destinations:
        step = "other"
        tally.here = 0
        tally.after_server = tally.after_server or kind is Kind.SERVER
    else:
        return None
    tally.retries += 1
    return step


def wait(
    retries: int,
    retry_after: float | None,
    remaining: float,
    draw: Callable[[], float] = random.random,
) -> float | None:
    """Cuánto esperar antes del reintento número ``retries`` (desde 1), o ``None`` si no cabe.

    Exponencial y con azar completo; ``retry-after`` manda sobre ella.
    """
    seconds = retry_after
    if seconds is None:
        seconds = draw() * min(FIRST_WAIT * 2 ** (retries - 1), LONGEST_WAIT)
    return seconds if seconds < remaining else None
