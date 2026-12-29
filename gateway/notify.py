"""Envía los avisos de consumo por el webhook de cada organización (T4-06).

Un aviso se anota una vez por umbral, al liquidar. Aquí se envía, firmado, hasta 5 veces si el
receptor falla. Con varios procesos, cada aviso lo aparta uno solo.
"""

import asyncio
import contextlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from catalog.webhooks import signature
from core.net import NetworkError, Outbound, Request, Timeouts
from usage.budgets import Notice, close_connection, delivered, pending

log = logging.getLogger("kronllm.notify")
EVERY = 5.0
TIMEOUTS = Timeouts(connect=5, idle=10)


class Notifier:
    def __init__(self, outbound: Outbound) -> None:
        self._outbound = outbound
        self._thread = ThreadPoolExecutor(1, "kronllm-notify")
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                for notice in await loop.run_in_executor(self._thread, pending):
                    ok = await self.send(notice)
                    await loop.run_in_executor(self._thread, partial(delivered, notice.id, ok=ok))
            except Exception:
                # Sin base, o sin red: se vuelve a intentar en la siguiente vuelta.
                log.warning("no se pudieron enviar los avisos de consumo")
            await asyncio.sleep(EVERY)

    async def send(self, notice: Notice) -> bool:
        body = json.dumps(notice.body, ensure_ascii=False).encode()
        headers = {
            "content-type": "application/json",
            "x-kronllm-event-id": str(notice.body["id"]),
            "x-kronllm-signature": signature(notice.secret, int(time.time()), body),
        }
        try:
            request = Request("POST", notice.url, headers, body)
            async with self._outbound.send(request, TIMEOUTS) as reply:
                async for _ in reply.body:
                    pass
                return 200 <= reply.status < 300
        except NetworkError:
            return False

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        closing = asyncio.get_running_loop().run_in_executor(self._thread, close_connection)
        await asyncio.wait({closing}, timeout=5)
        self._thread.shutdown(wait=False, cancel_futures=True)
