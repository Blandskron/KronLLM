"""La única salida de red. Resuelve el nombre, comprueba la IP y conecta a esa misma IP (A-04).

Quien registra un proveedor escribe su dirección: sin esto, podría leer la red interna o los
metadatos de la nube. Se comprueba **al abrir cada conexión**, no al registrar: el DNS puede
cambiar después. No se siguen redirecciones ni se usan los proxies del entorno.

Cada error dice si la petición pudo llegar al proveedor. De eso depende que se pueda repetir sin
pagar dos veces (ADR-09); aquí nunca se repite nada.
"""

import ipaddress
import logging
import re
import socket
import ssl
from collections.abc import AsyncGenerator, AsyncIterator, Iterable, Iterator, Mapping
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import anyio
import httpcore2

from core.secret import Secret
from core.settings import HOST

# Al depurar, la biblioteca escribe las cabeceras de la respuesta: llevan datos de la cuenta.
logging.getLogger("httpcore2").setLevel(logging.WARNING)

type IP = ipaddress.IPv4Address | ipaddress.IPv6Address

# Lo que una nube cuenta a sus máquinas, credenciales incluidas. No se puede autorizar. Lo demás
# de este tipo (169.254.0.0/16) es de enlace local. Consultado el 2026-12-26:
METADATA = tuple(
    map(
        ipaddress.ip_network,
        (
            # Pública, y aun así interna de Azure:
            # https://learn.microsoft.com/azure/virtual-network/what-is-ip-address-168-63-129-16
            "168.63.129.16/32",
            # https://www.alibabacloud.com/help/en/ecs/user-guide/view-instance-metadata
            "100.100.100.200/32",
            # https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/instancedata-data-retrieval.html
            "fd00:ec2::/32",
            # https://docs.cloud.google.com/compute/docs/metadata/querying-metadata
            "fd20:ce::254/128",
            # https://docs.oracle.com/iaas/Content/Compute/Tasks/gettingmetadata.htm
            "fd00:c1::a9fe:a9fe/128",
        ),
    )
)
# Traducen a IPv4: la dirección real son los últimos 32 bits.
NAT64 = tuple(map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48")))
# Lo único que IPv6 reparte en Internet. Lo demás no es público, aunque no conste como privado.
GLOBAL_V6 = ipaddress.ip_network("2000::/3")

MAX_RESPONSE = 64 * 1024 * 1024
HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")
HEADER_VALUE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")
# Las pone esta capa. Otra cambiaría el servidor, el tamaño o el formato de la respuesta.
OWN_HEADERS = {
    *("host", "connection", "content-length", "transfer-encoding", "accept-encoding"),
    *("te", "trailer", "upgrade", "expect"),
}


class NetworkError(Exception):
    """Su texto nombra el servidor, nunca la dirección entera, las cabeceras ni el cuerpo."""


class Blocked(NetworkError):
    """No se permite ir ahí. No se envió nada."""


class NotConnected(NetworkError):
    """No se llegó a conectar. No se envió nada."""


class Interrupted(NetworkError):
    """Se cortó después de empezar a enviar: **pudo cobrarse**."""


class TimedOut(Interrupted):
    """El proveedor dejó de responder: **pudo cobrarse**."""


class Unsafe(NetworkError):
    """Respondió algo que no se acepta: una redirección, comprimido o sin fin."""


@dataclass(frozen=True)
class Timeouts:
    """Segundos. ``idle`` es lo que puede pasar sin recibir ni un byte, no el total."""

    connect: float = 5
    idle: float = 60
    # Hasta el primer byte del cuerpo, desde que se envía. Sin él, ``idle``.
    first: float | None = None


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    # Lo que autentica va como ``Secret``.
    headers: Mapping[str, str | Secret[str]] = field(default_factory=dict)
    body: bytes = field(default=b"", repr=False)


@dataclass(frozen=True)
class Reply:
    status: int
    headers: Mapping[str, str]  # nombres en minúsculas
    body: AsyncIterator[bytes] = field(repr=False)


@dataclass(frozen=True)
class Address:
    scheme: str
    host: str
    port: int
    target: str  # ruta y parámetros

    @property
    def place(self) -> str:
        return place(self.host, self.port)

    @property
    def authority(self) -> str:
        """Sin el puerto cuando es el habitual, como en la cabecera ``Host``."""
        default = 443 if self.scheme == "https" else 80
        return self.place.removesuffix(f":{default}") if self.port == default else self.place

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.authority}{self.target}"


def place(host: str, port: int) -> str:
    """``servidor:puerto``, como se escribe en ``KRONLLM_PRIVATE_PROVIDERS``."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def parse(url: str) -> Address:
    """Se analiza una sola vez: lo que se comprueba es lo mismo que se usa."""
    wrong = Blocked("la dirección debe tener la forma https://servidor/ruta")
    # ``urlsplit`` borra tabuladores y saltos de línea; otros programas, no.
    if not re.fullmatch(r"[\x21-\x7e]+", url) or "\\" in url:
        raise wrong
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        raise wrong from None
    if parts.scheme not in {"https", "http"} or not HOST.fullmatch(host) or port == 0:
        raise wrong
    if "@" in parts.netloc:
        raise Blocked("la dirección no puede llevar usuario ni contraseña")
    if parts.fragment:
        raise wrong
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Address(parts.scheme, host, port or (443 if parts.scheme == "https" else 80), target)


def destination(url: str, private: frozenset[str]) -> Address:
    """La dirección, si se puede registrar. Su IP se comprueba después, al conectar."""
    address = parse(url)
    if address.scheme != "https" and address.place not in private:
        raise Blocked(
            f"{address.place} no usa https: solo se permite en la red propia, y autorizado en "
            "KRONLLM_PRIVATE_PROVIDERS"
        )
    return address


def _real(ip: IP) -> IP:
    """Una IPv4 envuelta en IPv6 se juzga como lo que es."""
    if isinstance(ip, ipaddress.IPv6Address):
        if any(ip in network for network in NAT64):
            return ipaddress.IPv4Address(ip.packed[-4:])
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def check(where: str, addresses: Iterable[str], *, private: bool) -> list[str]:
    """Las IP a las que se puede conectar. Una sola prohibida las descarta todas.

    Quedarse con las buenas dejaría que el DNS eligiera. ``private`` autoriza la red propia, no los
    metadatos de la nube.
    """
    found = [ipaddress.ip_address(address) for address in addresses]
    for ip in map(_real, found):
        never = ip.is_link_local or ip.is_multicast or ip.is_unspecified
        if never or any(ip in network for network in METADATA):
            raise Blocked(f"{where} lleva a una dirección que nunca se permite")
        public = ip.is_global and (ip.version == 4 or ip in GLOBAL_V6)
        if not public and not private:
            raise Blocked(
                f"{where} está en una red privada: para permitirlo, añádelo a "
                "KRONLLM_PRIVATE_PROVIDERS"
            )
    # Primero IPv4: muchos contenedores resuelven IPv6 sin tener salida por ella.
    return [str(ip) for ip in sorted(found, key=lambda ip: ip.version)]


async def lookup(host: str, port: int) -> list[str]:
    # En bytes no pasa por IDNA, que rechaza el guion bajo de algunos nombres de Docker.
    entries = await anyio.getaddrinfo(host.encode("ascii"), port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(entry[4][0]) for entry in entries))


class _Guarded(httpcore2.AsyncNetworkBackend):
    """Abre las conexiones. La URL conserva el nombre: con él se comprueba el certificado, y dos
    servidores que comparten IP no comparten conexión."""

    def __init__(self, private: frozenset[str]) -> None:
        self._private = private
        self._inner = httpcore2.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        where = place(host, port)
        missing = NotConnected(f"no se encuentra el servidor {where}")
        try:
            with anyio.fail_after(timeout):
                try:
                    found = await lookup(host, port)
                except OSError, UnicodeError:
                    raise missing from None
                addresses = check(where, found, private=where in self._private)
                if not addresses:
                    raise missing
                return await self._first(addresses, port, local_address, socket_options)
        except TimeoutError:
            raise httpcore2.ConnectTimeout from None

    async def _first(
        self,
        addresses: list[str],
        port: int,
        local_address: str | None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None,
    ) -> httpcore2.AsyncNetworkStream:
        """La primera que conteste, todas ya comprobadas. Aún no se ha enviado nada."""
        *others, last = addresses
        for address in others:
            try:
                return await self._inner.connect_tcp(
                    address, port, None, local_address, socket_options
                )
            except httpcore2.ConnectError, httpcore2.ConnectTimeout:
                continue
        return await self._inner.connect_tcp(last, port, None, local_address, socket_options)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        raise Blocked("solo se admiten conexiones TCP")

    async def sleep(self, seconds: float) -> None:
        await anyio.sleep(seconds)


def _headers(request: Request, address: Address) -> list[tuple[bytes, bytes]]:
    sent = {
        "Host": address.authority,
        "User-Agent": "KronLLM",
        # Comprimidos, unos kilobytes pueden ser gigabytes.
        "Accept-Encoding": "identity",
    }
    if request.body or request.method != "GET":
        sent["Content-Length"] = str(len(request.body))
    built = [(name.encode(), value.encode()) for name, value in sent.items()]
    for name, value in request.headers.items():
        if not HEADER_NAME.fullmatch(name) or name.lower() in OWN_HEADERS:
            raise ValueError("cabecera no admitida")
        text = value.reveal() if isinstance(value, Secret) else value
        # Se mira aquí: el error de la biblioteca enseñaría el valor. Es habitual que una
        # credencial leída de un archivo traiga un salto de línea.
        if not HEADER_VALUE.fullmatch(text):
            raise Blocked(f"la cabecera {name} lleva espacios, saltos de línea o símbolos")
        built.append((name.encode(), text.encode()))
    return built


@contextmanager
def _translated(where: str) -> Iterator[None]:
    try:
        yield
    except httpcore2.ConnectError as error:
        if isinstance(error.__cause__ or error.__context__, ssl.SSLError):
            raise NotConnected(f"el certificado o el TLS de {where} no es válido") from None
        raise NotConnected(f"no se pudo conectar con {where}") from None
    except httpcore2.ConnectTimeout, httpcore2.PoolTimeout:
        raise NotConnected(f"{where} no aceptó la conexión a tiempo") from None
    except httpcore2.TimeoutException:
        raise TimedOut(f"{where} dejó de responder") from None
    except httpcore2.NetworkError, httpcore2.ProtocolError:
        raise Interrupted(f"{where} cortó la conexión o no habla HTTP") from None


async def _body(
    response: httpcore2.Response, where: str, limit: int, idle: float, first: float
) -> AsyncGenerator[bytes]:
    """``first`` es el instante límite del primer byte."""
    received = 0
    with _translated(where):
        async with aclosing(response.aiter_stream()) as parts:
            wait = first - anyio.current_time()
            while True:
                try:
                    with anyio.fail_after(max(wait, 0)):
                        part = await anext(parts, None)
                except TimeoutError:
                    raise TimedOut(f"{where} dejó de responder") from None
                if part is None:
                    return
                received += len(part)
                if received > limit:
                    raise Unsafe(f"la respuesta de {where} supera {limit} bytes")
                yield part
                wait = idle


def _refusal(reply: Mapping[str, str], status: int) -> str | None:
    if 300 <= status < 400:
        # Seguirla llevaría la credencial y el contenido a donde diga el servidor.
        return "redirige: registra su dirección definitiva"
    if reply.get("content-encoding", "identity").lower() not in {"", "identity"}:
        return "responde comprimido sin que se le pida"
    return None


class Outbound:
    """Conexiones reutilizables hacia los proveedores. Una por proceso; se cierra al terminar.

    ``private`` son los ``servidor:puerto`` de la red propia que autoriza quien instala. Solo a
    ellos se puede ir sin TLS: por Internet, la credencial viajaría a la vista.
    """

    def __init__(
        self,
        private: frozenset[str] = frozenset(),
        *,
        max_response: int = MAX_RESPONSE,
    ) -> None:
        self._private = private
        self._max_response = max_response
        self._pool = httpcore2.AsyncConnectionPool(
            # Las autoridades del sistema. Para una propia, ``SSL_CERT_FILE``.
            ssl_context=ssl.create_default_context(),
            max_connections=1000,
            max_keepalive_connections=100,
            # Pasado este tiempo se vuelve a preguntar al DNS.
            keepalive_expiry=30,
            retries=0,
            network_backend=_Guarded(private),
        )

    @asynccontextmanager
    async def send(self, request: Request, timeouts: Timeouts) -> AsyncIterator[Reply]:
        """Envía una vez. Al salir se corta la conexión si la respuesta no se leyó entera."""
        address = destination(request.url, self._private)
        where = address.place
        url = httpcore2.URL(
            scheme=address.scheme, host=address.host, port=address.port, target=address.target
        )
        first = timeouts.idle if timeouts.first is None else timeouts.first
        limits = {
            **{"connect": timeouts.connect, "pool": timeouts.connect},
            # Entre partes del cuerpo cuenta ``_body``: aquí solo cabe un valor para todo.
            **{"read": max(first, timeouts.idle), "write": timeouts.idle},
        }
        prepared = httpcore2.Request(
            request.method,
            url,
            headers=_headers(request, address),
            content=request.body,
            extensions={"timeout": limits},
        )
        deadline = anyio.current_time() + timeouts.connect + first
        try:
            with _translated(where), anyio.fail_after(timeouts.connect + first):
                response = await self._pool.handle_async_request(prepared)
        except TimeoutError:
            raise TimedOut(f"{where} dejó de responder") from None
        try:
            headers = {
                name.decode("latin-1").lower(): value.decode("latin-1")
                for name, value in response.headers
            }
            if reason := _refusal(headers, response.status):
                raise Unsafe(f"{where} {reason}")
            async with aclosing(
                _body(response, where, self._max_response, timeouts.idle, deadline)
            ) as body:
                yield Reply(response.status, headers, body)
        finally:
            await response.aclose()

    async def aclose(self) -> None:
        await self._pool.aclose()


def probe(port: int, path: str = "/health/ready", seconds: float = 3) -> int | None:
    """El estado HTTP de ``kronllm serve`` en este mismo equipo, para la sonda del contenedor.

    Solo 127.0.0.1 y sin TLS: no sale de la máquina, y nadie elige adónde va. ``None`` si no
    responde a tiempo.
    """
    timeouts = {"connect": seconds, "read": seconds, "write": seconds, "pool": seconds}
    try:
        with httpcore2.ConnectionPool() as pool:
            url = f"http://127.0.0.1:{port}{path}"
            reply = pool.request("GET", url, extensions={"timeout": timeouts})
    except httpcore2.NetworkError, httpcore2.TimeoutException, httpcore2.ProtocolError:
        return None
    return reply.status
