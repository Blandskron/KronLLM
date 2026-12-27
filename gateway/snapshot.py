"""Lo que hace falta para atender una petición, en memoria: claves y rutas."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from access.keys import Keys, load_keys
from catalog.live import Reader, Routes
from tenancy.live import Live, Unavailable


@dataclass(frozen=True)
class Snapshot:
    keys: Keys
    routes: Routes


class Snapshots:
    """La vigente. Un solo hilo lee la base, y una lectura sirve a todas las que la esperan."""

    def __init__(self) -> None:
        reader = Reader()
        self._live = Live(lambda: Snapshot(load_keys(), reader.read()))
        self._thread = ThreadPoolExecutor(1, "kronllm-snapshot")
        self._reading: asyncio.Future[Snapshot | None] | None = None

    async def get(self) -> Snapshot:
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

    def _read(self) -> Snapshot | None:
        try:
            return self._live.get()
        except Unavailable:
            return None

    async def close(self) -> None:
        closing = asyncio.get_running_loop().run_in_executor(self._thread, self._live.close)
        await asyncio.wait({closing}, timeout=5)
        self._thread.shutdown(wait=False, cancel_futures=True)
