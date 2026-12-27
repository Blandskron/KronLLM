"""Una copia en memoria de algo de la base, para no consultarla en cada petición."""

import time
from collections.abc import Callable
from threading import Lock

from django.db import Error, close_old_connections, connections

# Con lo que tarde la consulta, revocar surte efecto muy por debajo de los 5 segundos prometidos.
REFRESH = 2.0


class Unavailable(Exception):
    """La base no responde y todavía no se había leído nada."""


class Live[T]:
    """Lo que devuelva ``load``, releído si tiene más de ``REFRESH`` segundos. Admite varios hilos.

    ``get`` consulta la base si toca releer: desde código asíncrono se llama en un hilo.
    """

    def __init__(self, load: Callable[[], T]) -> None:
        self._load = load
        self._lock = Lock()
        self._value: T | None = None
        self._read_at = 0.0
        self._failing = False

    def fresh(self) -> T | None:
        return self._value if time.monotonic() - self._read_at < REFRESH else None

    def last_resort(self) -> T | None:
        """Lo último leído, si la base falla: esperar a otra lectura no traería nada mejor."""
        return self._value if self._failing else None

    def get(self) -> T:
        if (value := self.fresh()) is not None:
            return value
        # Los demás esperan: responder con lo viejo mientras tanto alargaría una revocación.
        with self._lock:
            if (value := self.fresh()) is not None:
                return value
            # Desde antes de consultar: lo revocado durante la consulta puede no verse.
            started = time.monotonic()
            # Fuera de una petición de Django, nadie más descarta una conexión rota.
            close_old_connections()
            try:
                self._value = self._load()
                self._failing = False
            except Error:
                # Sin base se sigue con lo último: tampoco hay dónde revocar una clave.
                self._failing = True
                if self._value is None:
                    raise Unavailable from None
            self._read_at = started
            return self._value

    @staticmethod
    def close() -> None:
        """Cierra la conexión del hilo que leía. Cada uno tiene la suya."""
        connections.close_all()
