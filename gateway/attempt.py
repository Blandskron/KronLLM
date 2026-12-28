"""Un intento: enviar una llamada a un destino, una vez, y leer lo que responda.

Aquí no se repite nada. Todo fallo sale como ``UpstreamFailure``, que dice si se podría.
"""

from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import replace

from core.net import Blocked, NetworkError, NotConnected, Outbound, Reply, Request, Timeouts
from protocol.embeddings import Embed, Embeddings
from protocol.events import Event, Heartbeat, Interrupted, UpstreamError
from protocol.failure import Kind, UpstreamFailure
from protocol.model import Call, Effect, Loss, Lossy, Response
from protocol.reading import Malformed, Object, ProtocolError, as_object, loads
from providers.adapter import Adapter, Target
from providers.sse import Reader

# De un error solo interesa su código, que va al principio.
MAX_ERROR = 64 * 1024


class CannotExpress(ProtocolError):
    """Ese destino no puede cumplir lo pedido. Se sabe **antes** de enviar nada (ADR-08)."""

    def __init__(self, losses: tuple[Loss, ...]) -> None:
        self.losses = losses
        super().__init__(f"el modelo no admite: {', '.join(loss.what for loss in losses)}")


def _expressible(request: Lossy[Request]) -> Request:
    if broken := tuple(loss for loss in request.losses if loss.effect is Effect.CONTRACT):
        raise CannotExpress(broken)
    return request.value


@contextmanager
def _translated() -> Iterator[None]:
    """Con un 200 empezado, cualquier fallo pudo cobrarse, también una respuesta ilegible."""
    try:
        yield
    except Blocked:
        raise UpstreamFailure(Kind.BLOCKED) from None
    except NotConnected:
        raise UpstreamFailure(Kind.NOT_CONNECTED) from None
    except UpstreamError as error:
        raise UpstreamFailure(Kind.UNCERTAIN, code=error.kind) from None
    except NetworkError, Interrupted, Malformed:
        raise UpstreamFailure(Kind.UNCERTAIN) from None


async def _refusal(adapter: Adapter, reply: Reply) -> UpstreamFailure:
    body = bytearray()
    try:
        async for part in reply.body:
            body += part
            if len(body) > MAX_ERROR:
                break
    except NetworkError:
        pass  # el estado ya dice lo principal
    return adapter.classify(reply.status, reply.headers, bytes(body))


async def _whole(
    outbound: Outbound, adapter: Adapter, request: Request, timeouts: Timeouts
) -> Object:
    async with outbound.send(request, timeouts) as reply:
        if reply.status != 200:
            raise await _refusal(adapter, reply)
        body = b"".join([part async for part in reply.body])
        return as_object(loads(body, "response"), "response")


async def complete(
    outbound: Outbound, adapter: Adapter, target: Target, call: Call, timeouts: Timeouts
) -> Lossy[Response]:
    """La respuesta entera, con lo que se perdió al pedirla."""
    request = adapter.chat(replace(call, stream=False), target)
    with _translated():
        body = await _whole(outbound, adapter, _expressible(request), timeouts)
        return Lossy(adapter.read_chat(body), request.losses)


async def embed(
    outbound: Outbound, adapter: Adapter, target: Target, texts: Embed, timeouts: Timeouts
) -> Embeddings:
    request = _expressible(adapter.embeddings(texts, target))
    with _translated():
        body = await _whole(outbound, adapter, request, timeouts)
        return adapter.read_embeddings(body, texts)


@asynccontextmanager
async def stream(
    outbound: Outbound, adapter: Adapter, target: Target, call: Call, timeouts: Timeouts
) -> AsyncIterator[Lossy[AsyncGenerator[Event]]]:
    """Los eventos según llegan. Salir antes del final corta al proveedor.

    Si el proveedor no acepta la llamada, falla al entrar: aún se puede responder con un error.
    """
    request = adapter.chat(replace(call, stream=True), target)
    sending = outbound.send(_expressible(request), timeouts)
    with _translated():
        reply = await sending.__aenter__()
    try:
        if reply.status != 200:
            raise await _refusal(adapter, reply)
        async with aclosing(_events(adapter, reply)) as events:
            yield Lossy(events, request.losses)
    finally:
        await sending.__aexit__(None, None, None)


async def _events(adapter: Adapter, reply: Reply) -> AsyncGenerator[Event]:
    reader = Reader(adapter.decoder())
    with _translated():
        try:
            async for part in reply.body:
                event: Event | None = None
                for event in reader.feed(part):
                    yield event
                if event is None and not reader.done:
                    # Un comentario o medio evento: no dice nada, pero sigue vivo.
                    yield Heartbeat()
        except NetworkError:
            if not reader.done:
                raise
            # La respuesta ya estaba entera: solo se leía para poder reutilizar la conexión.
        for event in reader.close():
            yield event
