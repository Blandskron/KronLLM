"""En qué orden se prueban los destinos de un alias (T3-01).

Primero los de menor prioridad. Entre los de la misma, al azar según su peso: con pesos 3 y 1, el
primero va delante tres de cada cuatro veces. El orden entero sirve al fallback (T3-02).
"""

import random
from collections.abc import Callable, Sequence
from itertools import groupby
from typing import Protocol


class Ranked(Protocol):
    @property
    def priority(self) -> int: ...

    @property
    def weight(self) -> int: ...


def order[T: Ranked](candidates: Sequence[T], draw: Callable[[], float] = random.random) -> list[T]:
    """``draw`` da un número en [0, 1); se cambia en las pruebas."""
    found: list[T] = []
    ranked = sorted(candidates, key=lambda candidate: candidate.priority)
    for _, group in groupby(ranked, key=lambda candidate: candidate.priority):
        found += _weighted(list(group), draw)
    return found


def _weighted[T: Ranked](group: list[T], draw: Callable[[], float]) -> list[T]:
    """Elige uno por peso, y luego otro entre los que quedan, hasta acabar."""
    left, chosen = list(group), []
    while left:
        point, picked = draw() * sum(candidate.weight for candidate in left), len(left) - 1
        for position, candidate in enumerate(left):
            point -= candidate.weight
            if point < 0:
                picked = position
                break
        chosen.append(left.pop(picked))
    return chosen
