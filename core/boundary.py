"""La frontera de datos: si lo que se envía sale de la red propia (ADR-10, A-11).

``local`` lo declara quien administra. KronLLM no puede saber qué hay detrás de una dirección.
"""

from enum import StrEnum


class Boundary(StrEnum):
    LOCAL = "local"
    EXTERNAL = "external"
