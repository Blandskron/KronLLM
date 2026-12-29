"""El papel ``worker`` solo (T5-01): los trabajos de la instancia, sin atender peticiones."""

import asyncio
import logging

from core.net import Outbound
from gateway.notify import Notifier

log = logging.getLogger("kronllm.worker")


async def work(private: frozenset[str], stop: asyncio.Event | None = None) -> None:
    """Hasta que ``stop`` se active o se interrumpa. Con varios, solo uno trabaja a la vez."""
    outbound = Outbound(private)
    notifier = Notifier(outbound)
    notifier.start()
    try:
        await (stop or asyncio.Event()).wait()
    finally:
        await notifier.close()
        await outbound.aclose()
