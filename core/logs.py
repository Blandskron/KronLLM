"""Registros en JSON, una línea por hecho (A-02).

No se busca lo sensible para taparlo: solo se escribe lo que se sabe que no lo es. Un dato nuevo se
añade a ``Facts``, y el texto de otra biblioteca no se repite, porque puede citar contenido.
"""

import json
import logging
import sys
import traceback
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime


@dataclass
class Facts:
    """Lo que se sabe de la petición en curso. Nada de aquí lo elige libremente quien llama."""

    request_id: str
    correlation_id: str | None = None
    method: str | None = None
    # La plantilla, como «/v1/models/{alias}». La dirección real puede llevar cualquier cosa.
    route: str | None = None
    # La parte pública de la clave, como en «kronllm keys list».
    key: str | None = None
    # Solo si existe y la clave puede usarlo.
    alias: str | None = None
    stream: bool | None = None
    # Los enviados al proveedor, si se llegó a enviar alguno.
    attempts: int | None = None
    status: int | None = None
    code: str | None = None
    duration_ms: float | None = None


facts: ContextVar[Facts | None] = ContextVar("facts", default=None)


def note(**found: str | bool | int) -> None:
    """Añade algo a la petición en curso, si la hay."""
    if (about := facts.get()) is not None:
        for name, value in found.items():
            if not hasattr(about, name):
                raise AttributeError(name)
            setattr(about, name, value)


def place(error: BaseException) -> str:
    """Dónde falló. Nunca su mensaje: puede llevar contenido."""
    last = traceback.extract_tb(error.__traceback__)[-1:]
    return f"{last[0].filename}:{last[0].lineno}" if last else "?"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        moment = datetime.fromtimestamp(record.created, UTC)
        entry: dict[str, object] = {
            "time": moment.isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": self._message(record),
        }
        if record.exc_info and (error := record.exc_info[1]) is not None:
            entry["error"] = f"{type(error).__name__} en {place(error)}"
        if (about := facts.get()) is not None:
            entry |= {name: value for name, value in asdict(about).items() if value is not None}
        # En ASCII: válido con cualquier codificación de la salida.
        return json.dumps(entry)

    @staticmethod
    def _message(record: logging.LogRecord) -> str:
        source = record.name.partition(".")[0]
        if source == "kronllm":
            return record.getMessage()
        if source == "uvicorn":
            # Son textos fijos, o por qué no se abre el puerto. Detrás puede ir una traza.
            return record.getMessage().partition("\n")[0]
        return f"aviso de una biblioteca, en {record.pathname}:{record.lineno}"


def configure() -> None:
    """Todo a la salida estándar. Solo en ``serve``: las demás órdenes hablan con una persona."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
    logging.getLogger("kronllm").setLevel(logging.INFO)
    for name in ("django", "django.server"):
        other = logging.getLogger(name)
        other.handlers.clear()
        other.propagate = True
    # Si falla la propia salida, Python escribiría en la de errores el registro sin tratar.
    logging.raiseExceptions = False
