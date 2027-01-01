"""T3-01: en qué orden se prueban los destinos de un alias."""

from collections import Counter
from dataclasses import dataclass

from routing.order import order


@dataclass(frozen=True)
class Candidate:
    name: str
    priority: int = 1
    weight: int = 1


def test_the_lowest_priority_goes_first() -> None:
    found = order([Candidate("b", 2), Candidate("c", 3), Candidate("a", 1)])
    assert [candidate.name for candidate in found] == ["a", "b", "c"]


def test_among_equals_the_weight_decides() -> None:
    heavy, light = Candidate("pesado", weight=3), Candidate("ligero", weight=1)
    # Un sorteo que recorre el intervalo [0, 1) de forma pareja.
    firsts = Counter(
        order([heavy, light], lambda n=n: n / 400)[0].name  # type: ignore[misc]
        for n in range(400)
    )
    assert firsts == {"pesado": 300, "ligero": 100}


def test_every_candidate_is_kept_once() -> None:
    group = [Candidate(str(n), priority=n % 2 + 1, weight=n + 1) for n in range(6)]
    found = order(group, lambda: 0.999)
    assert sorted(found, key=lambda c: c.name) == sorted(group, key=lambda c: c.name)
    assert [candidate.priority for candidate in found] == [1, 1, 1, 2, 2, 2]


def test_a_draw_at_the_edge_still_picks_one() -> None:
    assert order([Candidate("solo")], lambda: 0.9999999) == [Candidate("solo")]
