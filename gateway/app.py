"""El plano de datos: ``/v1``, con la forma de OpenAI, y las sondas.

Una petición, un destino, un intento.
"""

import asyncio
import logging
import math
import re
import time
import unicodedata
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Hashable,
    Sequence,
)
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from access.keys import Caller
from catalog.live import Route, Routes
from core.logs import facts, note
from core.net import Outbound, Timeouts
from core.secret import Secret
from gateway import attempt, chat_completions, embeddings, tracing
from gateway.attempt import CannotExpress
from gateway.errors import NO_RETRY, ApiError, describe
from gateway.idempotency import VALID, Found, Idempotency, Recording, fingerprint
from gateway.journal import CLIENT_CLOSED, SPENT, Journal
from gateway.metrics import CONTENT_TYPE, Metrics, Served, allowed
from gateway.notify import Notifier
from gateway.snapshot import Shared, Snapshot, snapshots
from gateway.tracing import Tracing
from protocol.events import BlockDelta, BlockStart, Event, Finished
from protocol.failure import Kind, UpstreamFailure
from protocol.model import Call, Effect, Loss, Refusal, Stop, ToolCall
from protocol.reading import Json, Object, ProtocolError, as_object, loads, wire
from providers import capabilities
from providers.adapter import Target
from providers.capabilities import estimate
from routing import retry
from routing.breaker import UNAVAILABLE, Health, useful
from routing.order import order
from routing.shared import Coordinator, Local, Unavailable
from usage.budgets import DEFAULT_OUTPUT, Budgets, close_connection, most, reserve_in_thread
from usage.recorder import Ended, Recorder, Spent

BEARER = re.compile(r"Bearer +(\S+)", re.IGNORECASE)
NO_STORE = {"cache-control": "no-store"}


# Lo que solo puede arreglar quien administra, como una credencial rechazada. Sin contenido.
alerts = logging.getLogger("kronllm.provider")


@dataclass(frozen=True)
class Limits:
    """docs/arquitectura.md#tiempos-límite. En segundos y bytes."""

    body: int = 20 * 1024 * 1024
    upload: float = 60  # para recibir el cuerpo entero
    connect: float = 5
    first: float = 120
    idle: float = 60
    total: float = 600


# En el registro. Quien se fue no lo recibe.
GONE = "client_closed"


class Gone(Exception):
    """La aplicación se fue. No queda a quién responder."""


async def _unless_gone[T](receive: Receive, work: Coroutine[Any, Any, T]) -> T:
    """Hace ``work`` mientras la aplicación siga ahí. El cuerpo ya debe estar leído."""

    async def gone() -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    working, watching = asyncio.create_task(work), asyncio.create_task(gone())
    try:
        await asyncio.wait({working, watching}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done():
            raise Gone
        return working.result()
    finally:
        # Se espera a que acaben: cancelar ``work`` es lo que corta al proveedor.
        for task in (working, watching):
            task.cancel()
        await asyncio.gather(working, watching, return_exceptions=True)


def _dropped(losses: tuple[Loss, ...]) -> dict[str, str]:
    """Lo que se omitió. En ASCII: es lo único que toda biblioteca lee igual en una cabecera."""
    if not losses:
        return {}
    names = ", ".join(dict.fromkeys(loss.what for loss in losses))
    plain = unicodedata.normalize("NFKD", names).encode("ascii", "ignore").decode()
    return {"x-kronllm-dropped-params": plain}


# Donde ``_enter`` deja los presupuestos de la instantánea (T4-05).
BUDGETS = "kronllm.budgets"


def _json(body: Object, headers: dict[str, str] | None = None) -> Response:
    return Response(wire(body), 200, headers, "application/json")


class _Stream(Response):
    """Lo que ``work`` vaya enviando. Decide al empezar si es un stream o un error normal."""

    def __init__(self, work: Callable[[Scope, Receive, Send], Coroutine[Any, Any, None]]) -> None:
        super().__init__()
        self._work = work

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await _unless_gone(receive, self._work(scope, receive, send))
        except Gone:
            note(code=GONE)


def _part(data: bytes, *, more: bool = True) -> Message:
    return {"type": "http.response.body", "body": data, "more_body": more}


@dataclass(frozen=True)
class _Gateway:
    snapshots: Shared[Snapshot]
    recorder: Recorder
    outbound: Outbound
    limits: Limits
    # Cortes por destino (T3-03), y ritmo por clave y destino (T3-04): en memoria de este proceso
    # o, con varias réplicas, en Valkey (T5-02).
    shared: Coordinator = field(default_factory=Local)
    # Respuestas por ``Idempotency-Key`` (T3-05).
    idempotency: Idempotency = field(default_factory=Idempotency)
    # T4-05: las reservas consultan la base, fuera del bucle de eventos. Un solo hilo, como la
    # instantánea: así se puede cerrar su conexión al parar.
    budgeter: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(1, "kronllm-budget")
    )

    async def close_budgets(self) -> None:
        closing = asyncio.get_running_loop().run_in_executor(self.budgeter, close_connection)
        await asyncio.wait({closing}, timeout=5)
        self.budgeter.shutdown(wait=False, cancel_futures=True)

    # --- Entrar

    async def _enter(self, request: Request) -> tuple[Caller, Routes]:
        """Antes de leer el cuerpo: sin clave no se gasta memoria."""
        given = BEARER.fullmatch(request.headers.get("authorization", ""))
        snapshot = await self.snapshots.get()
        if given is None or (caller := snapshot.keys.find(given[1])) is None:
            text = "falta una clave de KronLLM válida: Authorization: Bearer kllm_…"
            headers = {"www-authenticate": "Bearer"}
            raise ApiError(401, "invalid_api_key", text, headers=headers)
        note(key=caller.key)
        request.scope[BUDGETS] = snapshot.budgets
        return caller, snapshot.routes

    async def _read(self, request: Request) -> Object:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        encoding = request.headers.get("content-encoding", "identity").lower()
        if media_type != "application/json" or encoding != "identity":
            text = "el cuerpo debe ser application/json, sin comprimir"
            raise ApiError(415, "unsupported_media_type", text)
        limit = self.limits.body
        too_large = ApiError(413, "request_too_large", f"el cuerpo supera {limit} bytes")
        length = request.headers.get("content-length", "")
        if length.isdecimal() and int(length) > limit:
            raise too_large
        body = bytearray()
        try:
            async with asyncio.timeout(self.limits.upload):
                async for part in request.stream():
                    body += part
                    if len(body) > limit:
                        raise too_large
        except TimeoutError:
            raise ApiError(408, "request_timeout", "el cuerpo no llegó a tiempo") from None
        except ClientDisconnect:
            raise Gone from None
        return as_object(loads(bytes(body), "body", unique=True), "body")

    def _find(self, caller: Caller, routes: Routes, alias: str) -> tuple[list[Route], bool]:
        """Los destinos que la clave puede usar, en el orden en que se prueban (T3-01), y si el
        alias deja probar otro tras un fallo que pudo cobrarse (ADR-09)."""
        found = routes.find(caller.organization_id, alias)
        allowed = [r for r in found.routes if _may(caller, alias, r)] if found else []
        if not found or not allowed:
            # Lo mismo si no existe que si no se puede usar. Y sin repetirlo: pudo ser una clave.
            text = "ese modelo no existe o tu clave no puede usarlo: mira /v1/models"
            raise ApiError(404, "model_not_found", text, "model")
        note(alias=alias)
        return order(allowed), found.retry_uncertain

    async def _spending(self, request: Request) -> tuple[Caller, Routes]:
        """Para lo que gasta: si ya no se puede anotar, no se gasta."""
        entered = await self._enter(request)
        if self.recorder.full:
            raise ApiError(503, "unavailable", "KronLLM no puede anotar más consumo")
        return entered

    def _spent(self, request: Request, caller: Caller, route: Route, kind: str) -> Spent:
        """Desde aquí la petición cuenta, acabe como acabe."""
        spent = Spent(caller, kind, route.alias, route.provider, route.model)
        request.scope[SPENT] = spent
        return spent

    def _target(self, route: Route) -> Target:
        if route.target is None:
            text = "KronLLM no puede abrir la credencial del proveedor: hay que volver a darla"
            raise ApiError(503, "credential_unreadable", text, headers=NO_RETRY)
        return route.target

    # --- Rutas

    async def models(self, request: Request) -> Response:
        caller, routes = await self._enter(request)
        known: list[Json] = []
        for found in routes.of(caller.organization_id):
            if allowed := [r for r in found.routes if _may(caller, found.alias, r)]:
                known.append(_model(allowed))
        return _json({"object": "list", "data": known})

    async def model(self, request: Request) -> Response:
        caller, routes = await self._enter(request)
        return _json(_model(self._find(caller, routes, request.path_params["alias"])[0]))

    async def chat(self, request: Request) -> Response:
        caller, routes = await self._spending(request)
        holder = uuid4().hex
        await self._admit(caller, holder)
        held: list[Tries] = []
        handed = False
        try:
            body = await self._read(request)

            async def make() -> Response:
                nonlocal handed
                response = await self._chat(request, caller, routes, body, held, holder)
                handed = isinstance(response, _Stream)
                return response

            return await self._once(request, caller, body, make)
        finally:
            if not handed:
                await self._done(caller, holder, *held)

    async def _chat(
        self,
        request: Request,
        caller: Caller,
        routes: Routes,
        body: Object,
        held: list[Tries],
        holder: str,
    ) -> Response:
        alias, parsed = chat_completions.parse_request(body)
        call, losses = _capped(caller, parsed.value), parsed.losses
        note(stream=call.stream)
        candidates, uncertain = self._find(caller, routes, alias)
        options, problem = _choose(candidates, call, losses)
        spent = self._spent(request, caller, options[0].route, "chat")
        spent.stream = call.stream
        if problem is not None:
            raise problem
        # Con presupuesto, las palabras ocupan pocas veces menos de 4 bytes por token.
        options = await self._reserve(request, caller, options, "chat", estimate(call) * 4)
        deadline = time.monotonic() + self.limits.total
        tries = Tries(options, uncertain, caller.key_id, caller.organization_id, deadline=deadline)
        held.append(tries)
        if not call.stream:
            return await _unless_gone(request.receive, self._complete(tries, spent))
        encoder = chat_completions.StreamEncoder(
            alias, int(time.time()), include_usage=chat_completions.wants_usage(body)
        )

        async def relay(scope: Scope, receive: Receive, send: Send) -> None:
            try:
                await self._relay(scope, receive, send, tries, encoder, spent)
            finally:
                await self._done(caller, holder, tries)

        return _Stream(relay)

    async def embed(self, request: Request) -> Response:
        caller, routes = await self._spending(request)
        holder = uuid4().hex
        await self._admit(caller, holder)
        held: list[Tries] = []
        try:
            return await self._embed(request, caller, routes, held)
        finally:
            await self._done(caller, holder, *held)

    async def _embed(
        self, request: Request, caller: Caller, routes: Routes, held: list[Tries]
    ) -> Response:
        body = await self._read(request)
        return await self._once(
            request, caller, body, lambda: self._embedding(request, caller, routes, body, held)
        )

    async def _embedding(
        self, request: Request, caller: Caller, routes: Routes, body: Object, held: list[Tries]
    ) -> Response:
        alias, embed, in_base64 = embeddings.parse_request(body)
        candidates, uncertain = self._find(caller, routes, alias)
        options = _usable([Option(route, Call(()), ()) for route in candidates])
        spent = self._spent(request, caller, options[0].route, "embeddings")
        size = sum(len(text.encode()) for text in embed.texts)
        options = await self._reserve(request, caller, options, "embeddings", size // 4)
        deadline = time.monotonic() + self.limits.total
        tries = Tries(options, uncertain, caller.key_id, caller.organization_id, deadline=deadline)
        held.append(tries)

        async def work() -> Response:
            async with self._total():
                while True:
                    option = await self._next(tries, spent)
                    try:
                        found = await attempt.embed(
                            self.outbound,
                            option.route.adapter,
                            self._target(option.route),
                            embed,
                            self._patient(),
                        )
                        await self._went(tries, Health.AVAILABILITY, ok=True)
                        break
                    except UpstreamFailure as failure:
                        if not await self._again(tries, failure):
                            raise
            spent.usage = found.usage
            return _json(embeddings.build_response(found, alias, in_base64))

        return await _unless_gone(request.receive, work())

    # --- Responder

    def _patient(self) -> Timeouts:
        """Sin streaming, el primer dato es ya la respuesta entera: solo la limita el total."""
        return Timeouts(self.limits.connect, self.limits.idle, self.limits.total)

    @asynccontextmanager
    async def _total(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(self.limits.total):
                yield
        except TimeoutError:
            raise UpstreamFailure(Kind.UNCERTAIN) from None

    async def _once(
        self,
        request: Request,
        caller: Caller,
        body: Object,
        make: Callable[[], Awaitable[Response]],
    ) -> Response:
        """Con ``Idempotency-Key``, una sola llega al proveedor y las demás reciben su respuesta."""
        given = request.headers.getlist("idempotency-key")
        if not given:
            return await make()
        if len(given) > 1 or not VALID.fullmatch(given[0]):
            text = "Idempotency-Key es un texto visible de 1 a 255 caracteres, una vez"
            raise ApiError(400, "invalid_request", text, "Idempotency-Key")
        key = (caller.key_id, request.url.path, given[0])
        print_ = fingerprint(body)
        deadline = time.monotonic() + self.limits.total
        while True:
            found, entry = self.idempotency.begin(key, print_)
            match found:
                case Found.CONFLICT:
                    text = "esa Idempotency-Key ya se usó con otro cuerpo"
                    raise ApiError(422, "idempotency_key_reused", text, "Idempotency-Key")
                case Found.DONE if entry.kept is not None:
                    note(code="replayed")
                    return entry.kept.response()
                case Found.RUNNING:
                    try:
                        await asyncio.wait_for(entry.done.wait(), deadline - time.monotonic())
                    except TimeoutError:
                        text = "la petición con esa Idempotency-Key sigue en curso"
                        raise ApiError(409, "idempotency_in_progress", text) from None
                    continue
            break
        try:
            response = await make()
        except Gone:
            self.idempotency.finish(key, entry, None)
            raise
        except Exception as error:
            response = _failure(error).response()
        return Recording(response, lambda kept: self.idempotency.finish(key, entry, kept))

    async def _reserve(
        self, request: Request, caller: Caller, options: list[Option], kind: str, input: int
    ) -> list[Option]:
        """T4-05: aparta de cada presupuesto que toca a la clave el mayor costo posible entre los
        destinos con precio en su moneda. Los demás se descartan: sin precio no se puede acotar."""
        budgets: Budgets = request.scope.get(BUDGETS) or Budgets()
        if not (limits := budgets.applying(caller)):
            return options
        currencies = {limit.currency for limit in limits}
        kept: list[Option] = []
        amounts: dict[str, int] = {}
        for option in options:
            route = option.route
            price = budgets.price(caller.organization_id, route.provider, route.model)
            if price is None or currencies != {price.currency}:
                continue
            output = 0 if kind == "embeddings" else _most_output(option)
            if (amount := most(price, kind, input, output)) is None:
                continue
            kept.append(option)
            amounts[price.currency] = max(amounts.get(price.currency, 0), amount)
        if not kept:
            text = "ese alias tiene presupuesto y ninguno de sus destinos tiene precio en su moneda"
            raise ApiError(503, "budget_unpriced", text, headers=NO_RETRY)
        loop = asyncio.get_running_loop()
        about = facts.get()
        identifier = uuid4() if about is None else UUID(hex=about.request_id)
        work = partial(reserve_in_thread, caller.organization_id, limits, amounts, identifier)
        if await loop.run_in_executor(self.budgeter, work) is not None:
            text = (
                "se acabó el presupuesto de este mes para tu clave, su proyecto o su organización"
            )
            raise ApiError(429, "budget_exceeded", text, headers=NO_RETRY)
        return kept

    async def _admit(self, caller: Caller, holder: str) -> None:
        """El ritmo de la clave (T3-04): antes de leer el cuerpo."""
        try:
            wait = await self.shared.admit(caller.key_id, caller.per_minute, caller.at_once, holder)
        except Unavailable:
            text = "KronLLM no puede comprobar el ritmo de tu clave ahora: inténtalo de nuevo"
            raise ApiError(503, "unavailable", text) from None
        if wait is not None:
            text = (
                "tu clave supera su ritmo o sus peticiones a la vez: espera lo que dice retry-after"
            )
            raise ApiError(429, "rate_limited", text, headers=_after(wait))

    async def _done(self, caller: Caller, holder: str, *held: Tries) -> None:
        """Libera lo que ocupó la petición: su sitio en la clave y en su último destino."""
        for tries in held:
            await self._free(tries)
        await self.shared.release(caller.key_id, caller.at_once, holder)

    async def _free(self, tries: Tries) -> None:
        if tries.holding is not None:
            where, at_once = tries.holding
            tries.holding = None
            await self.shared.release(where, at_once, tries.holder)

    async def _next(self, tries: Tries, spent: Spent) -> Option:
        """El destino del intento que empieza, que se cuenta y se anota. Se salta los cortados
        (T3-03) y los que van al límite de su ritmo (T3-04)."""
        await self._free(tries)
        paused: list[float] = []
        busy: list[float] = []
        while True:
            route = tries.options[tries.index].route
            where = _where(tries, tries.options[tries.index])
            if not await self.shared.closed_for(where, tries.key):
                paused.append(await self.shared.wait(where, tries.key))
            elif (wait := await self._pace(where, route, tries.holder)) is not None:
                busy.append(wait)
            else:
                tries.holding = (where, route.at_once)
                break
            if tries.index + 1 == len(tries.options):
                if busy:
                    text = "los destinos de ese alias van al límite de su ritmo: espera lo que dice"
                    text += " retry-after"
                    raise ApiError(429, "rate_limited", text, headers=_after(min(busy)))
                text = "el proveedor falla una y otra vez: KronLLM espera antes de volver a probar"
                raise ApiError(503, "provider_paused", text, headers=_after(min(paused)))
            tries.index += 1
        option = tries.options[tries.index]
        spent.provider, spent.model = option.route.provider, option.route.model
        spent.attempts += 1
        note(attempts=spent.attempts)
        tracing.attempt(spent.provider, spent.model, spent.attempts)
        return option

    async def _pace(self, where: Hashable, route: Route, holder: str) -> float | None:
        try:
            return await self.shared.admit(where, route.per_minute, route.at_once, holder)
        except Unavailable:
            text = "KronLLM no puede comprobar el ritmo de ese destino ahora: inténtalo de nuevo"
            raise ApiError(503, "unavailable", text) from None

    async def _went(self, tries: Tries, health: Health, *, ok: bool) -> None:
        """Lo que dice el intento de ahora sobre la salud de su destino (T3-03). Un fallo cuenta una
        vez por petición y destino: los reintentos no lo multiplican."""
        where = _where(tries, tries.options[tries.index])
        if ok:
            await self.shared.succeeded(where, tries.key, health)
        elif (where, health) not in tries.counted:
            tries.counted.add((where, health))
            await self.shared.failed(where, tries.key, health)

    async def _again(self, tries: Tries, failure: UpstreamFailure) -> bool:
        """Si se puede intentar otra vez, espera lo que toque y dice dónde (T3-02)."""
        tracing.failed(failure.kind.value)
        if failure.kind in UNAVAILABLE:
            await self._went(tries, Health.AVAILABILITY, ok=False)
        rule = retry.RULES[failure.kind]
        if rule.alert:
            alerts.warning("un proveedor necesita a quien administra: %s", failure.kind.value)
        remaining = tries.deadline - time.monotonic()
        pause = retry.wait(tries.tally.retries + 1, failure.retry_after, remaining)
        step = retry.next_step(
            failure.kind,
            tries.tally,
            more_destinations=tries.index + 1 < len(tries.options),
            uncertain_allowed=tries.uncertain,
            can_wait=pause is not None,
        )
        if step == "same" and pause is not None:
            await asyncio.sleep(pause)
            return True
        if step == "other":
            tries.index += 1
            return True
        failure.retried = tries.tally.retries > 0
        return False

    async def _complete(self, tries: Tries, spent: Spent) -> Response:
        async with self._total():
            while True:
                option = await self._next(tries, spent)
                route = option.route
                try:
                    answer = await attempt.complete(
                        self.outbound,
                        route.adapter,
                        self._target(route),
                        option.call,
                        self._patient(),
                    )
                    break
                except UpstreamFailure as failure:
                    if not await self._again(tries, failure):
                        raise
        response = answer.value
        spent.usage = response.usage
        await self._went(tries, Health.AVAILABILITY, ok=True)
        await self._went(tries, Health.QUALITY, ok=useful(response, option.call.response_format))
        with _already_paid():
            built = chat_completions.build_response(response, route.alias, int(time.time()))
        return _json(built, _dropped((*option.losses, *answer.losses, *response.losses)))

    async def _relay(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        tries: Tries,
        encoder: chat_completions.StreamEncoder,
        spent: Spent,
    ) -> None:
        started = False
        timeouts = Timeouts(self.limits.connect, self.limits.idle, self.limits.first)
        try:
            async with self._total():
                while True:
                    option = await self._next(tries, spent)
                    route, losses, said = option.route, option.losses, False
                    target = self._target(route)
                    try:
                        async with attempt.stream(
                            self.outbound, route.adapter, target, option.call, timeouts
                        ) as answer:
                            async for event in answer.value:
                                said = said or _says_something(event)
                                if isinstance(event, Finished):
                                    spent.usage = event.usage
                                    await self._went(tries, Health.AVAILABILITY, ok=True)
                                    good = event.stop is not Stop.FAILED and (
                                        said or event.stop in {Stop.LENGTH, Stop.REFUSED}
                                    )
                                    await self._went(tries, Health.QUALITY, ok=good)
                                with _already_paid():
                                    data = encoder.feed(event)
                                if not started:
                                    # Hasta aquí, un fallo todavía sale con su código HTTP, y se
                                    # puede intentar otra vez: la aplicación no ha visto nada.
                                    await send(_stream_start(_dropped((*losses, *answer.losses))))
                                    started = True
                                if data:
                                    await send(_part(data))
                                if isinstance(event, Finished):
                                    await _drain(answer.value)
                                    break
                        break
                    except UpstreamFailure as refused:
                        # Con contenido ya enviado no se cambia de proveedor a mitad (ADR-09).
                        if started or not await self._again(tries, refused):
                            raise
            await send(_part(b"", more=False))
        except Exception as error:
            failure = _failure(error)
            if not started:
                await failure.response()(scope, receive, send)
                return
            # Cerrar sin más escondería el fallo: los SDK darían por buena la mitad (ADR-09).
            async with asyncio.timeout(self.limits.connect):
                await send(_part(b"data: " + wire(failure.body()) + b"\n\n"))
                await send(_part(b"", more=False))


class _already_paid:
    """El proveedor respondió, pero no se puede contar en Chat Completions."""

    def __enter__(self) -> None: ...

    def __exit__(self, kind: object, error: BaseException | None, _: object) -> None:
        if isinstance(error, ProtocolError):
            raise UpstreamFailure(Kind.UNCERTAIN) from None


async def _drain(events: AsyncIterator[Event]) -> None:
    """Lo que queda tras el final. Leerlo permite usar la conexión otra vez."""
    with suppress(TimeoutError):
        async with asyncio.timeout(1):
            async for _ in events:
                pass


def _stream_start(headers: dict[str, str]) -> Message:
    sent = {"content-type": "text/event-stream", "cache-control": "no-cache", **headers}
    # Para que nginx no junte los trozos.
    sent["x-accel-buffering"] = "no"
    encoded = [(name.encode(), value.encode()) for name, value in sent.items()]
    return {"type": "http.response.start", "status": 200, "headers": encoded}


def _model(routes: list[Route]) -> Object:
    first = routes[0]
    about: Object = {"id": first.alias, "object": "model", "created": first.created}
    # Lo que se sabe que admite cualquiera de sus destinos, y de dónde sale. Sin nombrarlos.
    known = capabilities.common([route.capabilities for route in routes]).known()
    return {**about, "owned_by": "kronllm", "capabilities": known}


def _may(caller: Caller, alias: str, route: Route) -> bool:
    return caller.may_use(alias, route.boundary, f"{route.provider}/{route.model}")


def _capped(caller: Caller, call: Call) -> Call:
    """T4-07: el tope de salida de la organización o del proyecto."""
    cap = caller.max_output_tokens
    if cap is None:
        return call
    if call.max_output_tokens is None:
        return replace(call, max_output_tokens=cap)
    if call.max_output_tokens > cap:
        text = f"tu organización o tu proyecto limitan la salida a {cap} tokens"
        raise ApiError(400, "output_limit_exceeded", text, "max_tokens")
    return call


def _most_output(option: Option) -> int:
    """La salida que puede llegar: la pedida, la declarada del modelo o una prudente."""
    asked = option.call.max_output_tokens
    declared = option.route.capabilities.declared_limit("max_output_tokens")
    found = [value for value in (asked, declared) if value is not None]
    return min(found) if found else DEFAULT_OUTPUT


@dataclass(frozen=True)
class Option:
    """Un destino que puede cumplir lo pedido, con la llamada como le llega y lo que se pierde."""

    route: Route
    call: Call
    losses: tuple[Loss, ...]


@dataclass
class Tries:
    """Los intentos de una petición: dónde va, cuántos lleva y hasta cuándo puede (T3-02)."""

    options: list[Option]
    uncertain: bool
    # La clave que llama: sus fallos solos solo le cortan a ella (T3-03).
    key: Hashable = None
    organization: Hashable = None
    index: int = 0
    # El destino que ocupa ahora, para liberarlo (T3-04).
    holding: tuple[Hashable, int | None] | None = None
    counted: set[tuple[object, ...]] = field(default_factory=set)
    tally: retry.Tally = field(default_factory=retry.Tally)
    # Como ``_total``: todos los intentos y sus esperas caben en el plazo de la petición.
    deadline: float = 0.0
    # Quién ocupa el hueco de concurrencia, para liberar ese y no otro (T5-02).
    holder: str = field(default_factory=lambda: uuid4().hex)


def _choose(
    candidates: list[Route], call: Call, losses: tuple[Loss, ...]
) -> tuple[list[Option], Exception | None]:
    """Los destinos que pueden cumplir lo pedido, en orden (ADR-08). Si ninguno, el primero y por
    qué no puede."""
    found: list[Option] = []
    first: tuple[Option, Exception] | None = None
    for route in candidates:
        judged = capabilities.judge(call, route.capabilities)
        lost = (*losses, *judged.losses)
        problem: Exception | None = None
        if broken := tuple(loss for loss in lost if loss.effect is Effect.CONTRACT):
            problem = CannotExpress(broken)
        elif (param := capabilities.overflow(judged.value, route.capabilities)) is not None:
            text = f"no cabe en el contexto del modelo, según lo declarado de «{route.alias}»"
            problem = ApiError(400, "context_length_exceeded", text, param)
        option = Option(route, judged.value, lost)
        if problem is None:
            found.append(option)
        elif first is None:
            first = (option, problem)
    if found:
        return _usable(found), None
    if first is None:
        raise LookupError("un alias sin destinos no llega aquí")
    return [first[0]], first[1]


def _after(wait: float) -> dict[str, str]:
    return {"retry-after": str(max(1, math.ceil(wait)))}


def _where(tries: Tries, option: Option) -> tuple[object, ...]:
    """Un destino, para su corte: de quién es, a qué proveedor va y con qué modelo."""
    return (tries.organization, option.route.provider, option.route.model)


def _says_something(event: Event) -> bool:
    match event:
        case BlockDelta(text=text):
            return bool(text.strip())
        case BlockStart(block=block):
            return isinstance(block, ToolCall | Refusal)
    return False


def _usable(options: list[Option]) -> list[Option]:
    """Sin los que tienen la credencial ilegible, salvo que no quede otro: entonces dice eso."""
    return [option for option in options if option.route.target is not None] or options[:1]


type Handler = Callable[[Request], Awaitable[Response]]


def _answering(handler: Handler) -> Handler:
    async def endpoint(request: Request) -> Response:
        try:
            return await handler(request)
        except Gone:
            note(code=GONE)
            return Response(status_code=CLIENT_CLOSED)
        except Exception as error:
            return _failure(error).response()

    return endpoint


def _failure(error: Exception) -> ApiError:
    failure = describe(error)
    note(code=failure.code)
    return failure


async def _no_route(request: Request, error: Exception) -> Response:
    if isinstance(error, HTTPException) and error.status_code == 405:
        text = "esa ruta no admite ese método"
        return _failure(ApiError(405, "method_not_allowed", text)).response()
    return _failure(ApiError(404, "not_found", "esa ruta no existe")).response()


# --- Sondas. Sin clave: solo dicen si funciona y qué parte no.


async def _live(_: Request) -> Response:
    """No mira nada de fuera: si no responde, lo que hay que reiniciar es KronLLM."""
    return _json({"ok": True}, NO_STORE)


def _ready(failing: Shared[Sequence[str]]) -> Handler:
    async def endpoint(_: Request) -> Response:
        broken = await failing.get()
        body: Object = {"ok": not broken, "failing": list[Json](broken)}
        return Response(wire(body), 503 if broken else 200, NO_STORE, "application/json")

    return endpoint


def _metrics(metrics: Metrics, recorder: Recorder, token: Secret[str] | None) -> Handler:
    may = allowed(token)

    async def endpoint(request: Request) -> Response:
        if token is None:
            raise ApiError(404, "not_found", "esa ruta no existe")
        if not may(request.headers.get("authorization")):
            text = "falta el token de métricas: Authorization: Bearer …"
            raise ApiError(
                401, "invalid_metrics_token", text, headers={"www-authenticate": "Bearer"}
            )
        body = metrics.render(recorder.pending).encode()
        return Response(body, 200, NO_STORE, CONTENT_TYPE)

    return endpoint


def _served(spent: Spent, ended: Ended) -> Served:
    first = ended.first_ms if spent.stream else None
    return Served(
        spent.kind,
        spent.alias,
        spent.provider,
        spent.model,
        ended.status,
        ended.code,
        ended.duration_ms / 1000,
        None if first is None else first / 1000,
        spent.attempts,
        spent.usage.input,
        spent.usage.output,
    )


def create_app(
    failing: Callable[[], Sequence[str]],
    private: frozenset[str] = frozenset(),
    limits: Limits = Limits(),
    *,
    worker: bool = True,
    metrics_token: Secret[str] | None = None,
    traces: Tracing | None = None,
    shared: Coordinator | None = None,
) -> FastAPI:
    """``failing`` dice qué parte de la instancia no está lista. Puede consultar la base.

    Sin ``worker`` (papel ``gateway``), no envía avisos: los envía el proceso ``worker``.
    Sin ``metrics_token``, ``/metrics`` no existe. Sin ``traces``, no hay trazas. Sin ``shared``,
    ritmo y cortes viven en este proceso.
    """
    traces = traces or Tracing(None)
    outbound, current = Outbound(private), snapshots()
    health = Shared(failing, "health")
    recorder = Recorder()
    metrics = Metrics()

    def record(spent: Spent, ended: Ended) -> None:
        recorder.add(spent, ended)
        metrics.served(_served(spent, ended))

    gateway = _Gateway(current, recorder, outbound, limits, shared or Local())
    notifier = Notifier(outbound)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        recorder.start()
        if worker:
            notifier.start()
        try:
            yield
        finally:
            # A la vez: si la base no responde, cada uno espera hasta 5 segundos.
            saved = asyncio.to_thread(recorder.close)
            closing = (current.close(), health.close(), gateway.close_budgets(), notifier.close())
            await asyncio.gather(*closing, saved, asyncio.to_thread(traces.close))
            await gateway.shared.aclose()
            await outbound.aclose()

    app = FastAPI(openapi_url=None, lifespan=lifespan, redirect_slashes=False)
    app.add_exception_handler(HTTPException, _no_route)
    app.add_middleware(Journal, record=record, observe=metrics.http, tracing=traces)
    for method, path, handler in (
        ("GET", "/health/live", _live),
        ("GET", "/health/ready", _ready(health)),
        ("GET", "/metrics", _metrics(metrics, recorder, metrics_token)),
        ("GET", "/v1/models", gateway.models),
        ("GET", "/v1/models/{alias}", gateway.model),
        ("POST", "/v1/chat/completions", gateway.chat),
        ("POST", "/v1/embeddings", gateway.embed),
    ):
        app.add_api_route(path, _answering(handler), methods=[method], response_model=None)
    return app
