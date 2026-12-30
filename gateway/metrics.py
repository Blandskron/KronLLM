"""Métricas para Prometheus, en su formato de texto (T5-03).

Sin contenido y con etiquetas acotadas: alias, proveedor y modelo los decide quien administra;
la ruta es la plantilla, no la dirección pedida. Nunca clave, usuario, organización ni petición.
Cada proceso cuenta lo suyo desde que arranca: Prometheus suma los procesos y entiende el reinicio.
"""

import hmac
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from core.secret import Secret

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
# Segundos. Hasta dos minutos: un stream largo cae en +Inf, que también se cuenta.
BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
OTHER_ROUTE = "other"

type Labels = tuple[tuple[str, str], ...]


@dataclass
class _Histogram:
    buckets: list[int] = field(default_factory=lambda: [0] * len(BUCKETS))
    count: int = 0
    total: float = 0.0

    def observe(self, seconds: float) -> None:
        for index, bound in enumerate(BUCKETS):
            if seconds <= bound:
                self.buckets[index] += 1
        self.count += 1
        self.total += seconds


@dataclass(frozen=True)
class Served:
    """Una petición que llegó a un alias, como la cuenta el consumo."""

    kind: str
    alias: str
    provider: str
    model: str
    status: int
    code: str
    seconds: float
    first_seconds: float | None
    attempts: int
    input_tokens: int | None
    output_tokens: int | None


class Metrics:
    """Solo lo usa el bucle de eventos del servidor: no necesita cerrojos."""

    def __init__(self) -> None:
        self._http: defaultdict[Labels, int] = defaultdict(int)
        self._requests: defaultdict[Labels, int] = defaultdict(int)
        self._attempts: defaultdict[Labels, int] = defaultdict(int)
        self._tokens: defaultdict[Labels, int] = defaultdict(int)
        self._duration: defaultdict[Labels, _Histogram] = defaultdict(_Histogram)
        self._first: defaultdict[Labels, _Histogram] = defaultdict(_Histogram)

    def http(self, route: str | None, status: int) -> None:
        """Toda petición HTTP, también las que no llegan a un alias."""
        self._http[(("route", route or OTHER_ROUTE), ("status", str(status)))] += 1

    def served(self, done: Served) -> None:
        where = (("kind", done.kind), ("alias", done.alias))
        target = (*where, ("provider", done.provider), ("model", done.model))
        self._requests[(*target, ("status", str(done.status)), ("code", done.code))] += 1
        self._attempts[target] += done.attempts
        for direction, count in (("input", done.input_tokens), ("output", done.output_tokens)):
            if count is not None:
                self._tokens[(*target, ("direction", direction))] += count
        self._duration[where].observe(done.seconds)
        if done.first_seconds is not None:
            self._first[where].observe(done.first_seconds)

    def render(self, pending: int) -> str:
        lines: list[str] = []
        _counter(lines, "kronllm_http_requests", "Peticiones HTTP por ruta y estado.", self._http)
        _counter(
            lines,
            "kronllm_requests",
            "Peticiones que llegaron a un alias, por destino, estado y código de error.",
            self._requests,
        )
        _counter(
            lines,
            "kronllm_attempts",
            "Envíos al proveedor, con reintentos y otros destinos.",
            self._attempts,
        )
        _counter(
            lines,
            "kronllm_tokens",
            "Tokens que dijo el proveedor. Los que no dijo no se cuentan.",
            self._tokens,
        )
        _histogram(
            lines,
            "kronllm_request_duration_seconds",
            "Lo que tarda una petición, entera.",
            self._duration,
        )
        _histogram(
            lines,
            "kronllm_first_token_seconds",
            "Lo que tarda en empezar un stream.",
            self._first,
        )
        lines.append("# HELP kronllm_usage_pending Peticiones cuyo consumo espera a la base.")
        lines.append("# TYPE kronllm_usage_pending gauge")
        lines.append(f"kronllm_usage_pending {pending}")
        return "\n".join(lines) + "\n"


def allowed(token: Secret[str] | None) -> Callable[[str | None], bool]:
    """Quién puede leerlas: solo con ``Authorization: Bearer`` y el token configurado."""

    def check(header: str | None) -> bool:
        if token is None or header is None or not header.startswith("Bearer "):
            return False
        given = header.removeprefix("Bearer ").encode()
        return hmac.compare_digest(given, token.reveal().encode())

    return check


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels(labels: Iterable[tuple[str, str]]) -> str:
    inner = ",".join(f'{name}="{_escape(value)}"' for name, value in labels)
    return f"{{{inner}}}" if inner else ""


def _counter(lines: list[str], name: str, about: str, values: dict[Labels, int]) -> None:
    lines.append(f"# HELP {name}_total {about}")
    lines.append(f"# TYPE {name}_total counter")
    for labels, value in sorted(values.items()):
        lines.append(f"{name}_total{_labels(labels)} {value}")


def _histogram(lines: list[str], name: str, about: str, values: dict[Labels, _Histogram]) -> None:
    lines.append(f"# HELP {name} {about}")
    lines.append(f"# TYPE {name} histogram")
    for labels, histogram in sorted(values.items()):
        for bound, count in zip(BUCKETS, histogram.buckets, strict=True):
            lines.append(f"{name}_bucket{_labels((*labels, ('le', repr(bound))))} {count}")
        lines.append(f"{name}_bucket{_labels((*labels, ('le', '+Inf')))} {histogram.count}")
        lines.append(f"{name}_sum{_labels(labels)} {histogram.total}")
        lines.append(f"{name}_count{_labels(labels)} {histogram.count}")
