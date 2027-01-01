"""Lo que se lee de la base, en memoria: claves y rutas para atender, y si todo está listo."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from access.keys import Keys, load_keys
from catalog.live import Reader, Routes
from tenancy.live import Live, Unavailable
from usage.budgets import Budgets, load_budgets


@dataclass(frozen=True)
class Snapshot:
    keys: Keys
    routes: Routes
    # T4-05: qué presupuestos tocan a cada clave, con los precios de su organización.
    budgets: Budgets = field(default_factory=Budgets)


class Shared[T]:
    """Lo último leído. Un solo hilo lee la base, y una lectura sirve a todas las que la esperan."""

    def __init__(self, load: Callable[[], T], name: str) -> None:
        self._live = Live(load)
        self._thread = ThreadPoolExecutor(1, f"kronllm-{name}")
        self._reading: asyncio.Future[T | None] | None = None

    async def get(self) -> T:
        if (known := self._live.fresh()) is not None:
            return known
        if self._reading is None or self._reading.done():
            loop = asyncio.get_running_loop()
            self._reading = loop.run_in_executor(self._thread, self._read)
        if (known := self._live.last_resort()) is not None:
            return known
        # Quien se va no debe cancelar la lectura de los demás.
        if (known := await asyncio.shield(self._reading)) is None:
            raise Unavailable
        return known

    def _read(self) -> T | None:
        try:
            return self._live.get()
        except Unavailable:
            return None

    async def close(self) -> None:
        closing = asyncio.get_running_loop().run_in_executor(self._thread, self._live.close)
        await asyncio.wait({closing}, timeout=5)
        self._thread.shutdown(wait=False, cancel_futures=True)


def snapshots() -> Shared[Snapshot]:
    reader = Reader()
    return Shared(lambda: Snapshot(load_keys(), reader.read(), load_budgets()), "snapshot")
