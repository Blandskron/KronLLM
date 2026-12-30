"""Sin Valkey, una sola réplica de ``gateway`` por base (T5-02, ADR-04).

Dos réplicas sin compartir ritmo ni cortes aplicarían cada límite dos veces, en silencio. Así que la
que atiende tiene una fila con arrendamiento y la renueva; otra que arranque con la misma base no
la consigue y se detiene diciendo por qué. Quien la tiene es el equipo y el puerto: si el mismo
servidor se reinicia, la vuelve a tomar sin esperar a que caduque.
"""

import logging
import platform
import time
from threading import Event, Thread

from tenancy.lease import hold, release

log = logging.getLogger("kronllm.replica")
NAME = "gateway"
# Segundos. El arrendamiento dura 30: se renueva con margen para un par de fallos de la base.
RENEW = 10.0
# Al arrancar, lo que se espera a que caduque el de una réplica que murió sin dejarlo. Una viva
# lo renueva antes.
PATIENCE = 35.0

ALONE = (
    "ya hay otra réplica de gateway en marcha con esta base de datos. Para tener varias, todas"
    " necesitan KRONLLM_VALKEY_URL: sin él, cada una aplicaría sus propios límites y cortes"
)


class Sole:
    def __init__(self, port: int) -> None:
        self.holder = f"{platform.node()}:{port}"
        self._stop = Event()
        self._thread = Thread(target=self._renew, name="kronllm-replica", daemon=True)

    def take(self, patience: float = PATIENCE) -> bool:
        """Si esta puede atender. Si sí, empieza a renovar."""
        give_up = time.monotonic() + patience
        while not hold(NAME, self.holder):
            if time.monotonic() >= give_up:
                return False
            time.sleep(1)
        self._thread.start()
        return True

    def _renew(self) -> None:
        while not self._stop.wait(RENEW):
            try:
                if not hold(NAME, self.holder):
                    log.error("otra réplica de gateway tomó la base: configura KRONLLM_VALKEY_URL")
            except Exception as error:  # la base puede fallar un rato; se reintenta
                log.warning("no se pudo renovar la réplica de gateway: %s", type(error).__name__)

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(RENEW)
        release(NAME, self.holder)
