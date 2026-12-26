"""T1-04: la única salida de red (docs/seguridad.md, A-02, A-04 y A-17).

Los servidores son simulados y locales, con TLS de verdad. Los nombres se resuelven con una tabla:
ninguna prueba sale de este equipo.
"""

import datetime
import logging
import ssl
import sys
from collections.abc import Callable, Iterator
from ipaddress import ip_address
from pathlib import Path

import anyio
import httpcore2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from upstream import (
    Reply,
    Upstream,
    chat,
    chat_stream,
    cut_stream,
    endless_stream,
    error,
    redirect,
    running,
    slow,
)

from core import net
from core.net import (
    Blocked,
    Interrupted,
    NetworkError,
    NotConnected,
    Outbound,
    Request,
    TimedOut,
    Timeouts,
    Unsafe,
)
from core.secret import Secret

VALUE = "sk-semilla-que-no-debe-salir"
QUICK = Timeouts(connect=5, idle=5)


def fetch(
    outbound: Outbound, *requests: Request, timeouts: Timeouts = QUICK
) -> list[tuple[int, bytes]]:
    async def run() -> list[tuple[int, bytes]]:
        found = []
        try:
            # Si algo que debe cortarse no se corta, la prueba falla en vez de colgarse.
            with anyio.fail_after(10):
                for request in requests:
                    async with outbound.send(request, timeouts) as reply:
                        body = b"".join([part async for part in reply.body])
                        found.append((reply.status, body))
        finally:
            await outbound.aclose()
        return found

    return anyio.run(run)


def allowed(upstream: Upstream, *names: str, **options: object) -> Outbound:
    places = frozenset(f"{name}:{upstream.port}" for name in names or ("127.0.0.1",))
    return Outbound(places, **options)  # type: ignore[arg-type]


def ask(upstream: Upstream, **headers: str | Secret[str]) -> Request:
    return Request("POST", f"{upstream.url}/v1/chat/completions", headers, b'{"model": "m"}')


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """El DNS: cada nombre, con sus direcciones."""
    table: dict[str, list[str]] = {}

    async def lookup(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError
        return table[host]

    monkeypatch.setattr(net, "lookup", lookup)
    return table


# --- A dónde se puede ir

INTERNAL = [
    *("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "100.64.0.1", "192.0.0.192"),
    *("198.18.0.1", "240.0.0.1", "255.255.255.255", "::1", "fc00::1", "2001:db8::1", "2001::1"),
    # IPv4 dentro de IPv6: mapeada, compatible, 6to4 y NAT64.
    *("::ffff:127.0.0.1", "::127.0.0.1", "2002:7f00:1::", "64:ff9b::a00:1", "64:ff9b:1::a00:1"),
]
NEVER = [
    *("169.254.169.254", "169.254.170.2", "169.254.170.23", "fe80::1", "fe80::1%eth0"),
    *("168.63.129.16", "100.100.100.200", "fd00:ec2::254", "fd20:ce::254", "fd00:c1::a9fe:a9fe"),
    *("::ffff:169.254.169.254", "::ffff:168.63.129.16", "2002:a9fe:a9fe::", "64:ff9b::a9fe:a9fe"),
    *("0.0.0.0", "::", "224.0.0.1", "ff02::1"),  # noqa: S104
]


@pytest.mark.parametrize("address", [*INTERNAL, *NEVER])
def test_the_internal_network_is_closed(address: str) -> None:
    with pytest.raises(Blocked):
        net.check("x.test:443", [address], private=False)


@pytest.mark.parametrize("address", NEVER)
def test_cloud_metadata_cannot_be_authorized(address: str) -> None:
    with pytest.raises(Blocked, match="nunca"):
        net.check("x.test:443", [address], private=True)


@pytest.mark.parametrize("address", INTERNAL)
def test_a_private_address_can_be_authorized(address: str) -> None:
    [found] = net.check("x.test:443", [address], private=True)

    assert ip_address(found) == ip_address(address)


def test_one_forbidden_address_discards_the_rest() -> None:
    with pytest.raises(Blocked):
        net.check("x.test:443", ["8.8.8.8", "10.0.0.1"], private=False)
    with pytest.raises(Blocked):
        net.check("x.test:443", ["10.0.0.1", "169.254.169.254"], private=True)


def test_public_addresses_pass_and_ipv4_goes_first() -> None:
    # Con NAT64 se juzga la IPv4, pero se conecta a la dirección que dio el DNS.
    found = ["2606:4700::1111", "64:ff9b::808:808", "8.8.8.8"]

    assert net.check("x.test:443", found, private=False) == [found[2], found[0], found[1]]


# Windows no las entiende y pregunta por ellas a la red.
UNIX = pytest.mark.skipif(sys.platform == "win32", reason="escritura que Windows no entiende")


@pytest.mark.parametrize(
    "host",
    [
        *("127.0.0.1", "localhost"),
        *(pytest.param(host, marks=UNIX) for host in ("127.1", "2130706433", "0x7f000001")),
    ],
)
def test_no_spelling_of_this_machine_gets_through(host: str) -> None:
    """Con el DNS del sistema, que entiende escrituras que un filtro de texto no vería."""
    with pytest.raises(Blocked, match="red privada"):
        fetch(Outbound(), Request("GET", f"https://{host}/"))


# --- La dirección


@pytest.mark.parametrize(
    "url",
    [
        *(
            "",
            "x.test",
            "//x.test/",
            "ftp://x.test/",
            "file:///etc/passwd",
            "https://",
            "https:///x",
        ),
        *("https://x.test:0/", "https://x.test:99999/", "https://x.test:a/", "https://x.test/#a"),
        *(
            "https://x.test\\@evil.test/",
            "https://x.te\nst/",
            "https://x.test/a b",
            " https://x.test/",
        ),
        *("https://ñ.test/", "https://%31.test/", "https://[::1%25eth0]/", "https://*.test/"),
        *(f"https://u:{VALUE}@x.test/", f"https://{VALUE}@x.test/", "https://@x.test/"),
    ],
)
def test_odd_addresses_are_rejected(url: str) -> None:
    with pytest.raises(Blocked) as failure:
        net.parse(url)

    assert VALUE not in str(failure.value)


def test_an_address_is_taken_apart_once() -> None:
    address = net.parse("https://API.x.test./openai/v1?api-version=2")

    assert (address.place, address.target) == ("api.x.test:443", "/openai/v1?api-version=2")
    assert net.parse("http://[::1]:8000").place == "[::1]:8000"
    assert net.parse("http://[::1]:8000").target == "/"


# --- La conexión


def test_without_permission_nothing_reaches_a_private_server(upstream: Upstream) -> None:
    secure = ask(upstream).url.replace("http:", "https:")
    for outbound in (Outbound(), Outbound(frozenset({f"127.0.0.1:{upstream.port + 1}"}))):
        with pytest.raises(Blocked, match="KRONLLM_PRIVATE_PROVIDERS"):
            fetch(outbound, Request("GET", secure))

    assert upstream.requests == []


def test_without_tls_only_an_authorized_server(names: dict[str, list[str]]) -> None:
    names["x.test"] = ["8.8.8.8"]

    with pytest.raises(Blocked, match="https"):
        fetch(Outbound(), Request("GET", "http://x.test/"))


def test_an_authorized_server_answers(upstream: Upstream) -> None:
    upstream.reply(chat("Hola"), error(429))

    first, second = fetch(allowed(upstream), ask(upstream, Authorization="Bearer x"), ask(upstream))

    assert (first[0], second[0]) == (200, 429)
    assert b"Hola" in first[1]
    request = upstream.requests[0]
    assert (request.method, request.path) == ("POST", "/v1/chat/completions")
    assert request.json() == {"model": "m"}
    assert request.headers == {
        "host": f"127.0.0.1:{upstream.port}",
        "user-agent": "KronLLM",
        "accept-encoding": "identity",
        "content-length": "14",
        "authorization": "Bearer x",
    }


def test_the_name_is_checked_on_every_connection(
    monkeypatch: pytest.MonkeyPatch, upstream: Upstream
) -> None:
    """El nombre era público al registrarlo y ahora lleva a la red interna."""
    answers = iter([["127.0.0.1"], ["169.254.169.254"]])
    asked: list[str] = []

    async def lookup(host: str, port: int) -> list[str]:
        asked.append(host)
        return next(answers)

    monkeypatch.setattr(net, "lookup", lookup)
    upstream.always(Reply(headers={"Connection": "close"}))
    request = Request("GET", f"http://proveedor.test:{upstream.port}/")

    with pytest.raises(Blocked, match="nunca"):
        fetch(allowed(upstream, "proveedor.test"), request, request)

    # Una pregunta por conexión: no hay una segunda, sin comprobar, al conectar.
    assert asked == ["proveedor.test", "proveedor.test"]
    assert len(upstream.requests) == 1


def test_another_checked_address_is_tried_before_giving_up() -> None:
    tried: list[str] = []

    class Inner(httpcore2.AnyIOBackend):
        async def connect_tcp(
            self, host: str, *_: object, **__: object
        ) -> httpcore2.AsyncNetworkStream:
            tried.append(host)
            if host != "9.9.9.9":
                raise httpcore2.ConnectError
            return httpcore2.AsyncNetworkStream()

    guarded = net._Guarded(frozenset())
    guarded._inner = Inner()
    anyio.run(guarded._first, ["8.8.8.8", "9.9.9.9", "1.1.1.1"], 443, None, None)
    assert tried == ["8.8.8.8", "9.9.9.9"]
    with pytest.raises(httpcore2.ConnectError):
        anyio.run(guarded._first, ["8.8.8.8"], 443, None, None)


def test_environment_proxies_are_not_used(
    upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    upstream.reply(chat())

    assert fetch(allowed(upstream), ask(upstream))[0][0] == 200


# --- TLS


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Path]:
    """Un certificado autofirmado para un nombre, con su clave en el mismo archivo."""

    def build(name: str) -> Path:
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
        now = datetime.datetime.now(datetime.UTC)
        public = key.public_key()
        signed = (
            x509.CertificateBuilder(subject, subject, public, x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False
            )
            .sign(key, hashes.SHA256())
        )
        path = tmp_path_factory.mktemp("tls") / "servidor.pem"
        private = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        path.write_bytes(private + signed.public_bytes(serialization.Encoding.PEM))
        return path

    return build


@pytest.fixture
def secure(certificate: Callable[[str], Path]) -> Iterator[tuple[Upstream, Path]]:
    path = certificate("bueno.test")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(path)
    with running(context) as server:
        server.always(chat("Hola"))
        yield server, path


def test_the_certificate_must_match_the_name(
    secure: tuple[Upstream, Path], names: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dos nombres con la misma IP: la conexión validada para uno no sirve al otro."""
    server, path = secure
    names["bueno.test"] = names["otro.test"] = ["127.0.0.1"]
    good, other = (
        Request("GET", f"https://{name}:{server.port}/") for name in ("bueno.test", "otro.test")
    )
    monkeypatch.setenv("SSL_CERT_FILE", str(path))

    outbound = allowed(server, "bueno.test", "otro.test")
    with pytest.raises(NotConnected, match="certificado"):
        fetch(outbound, good, other)

    assert [request.headers["host"] for request in server.requests] == [f"bueno.test:{server.port}"]


def test_an_unknown_issuer_is_rejected(
    secure: tuple[Upstream, Path], names: dict[str, list[str]]
) -> None:
    server, _ = secure
    names["bueno.test"] = ["127.0.0.1"]

    with pytest.raises(NotConnected, match="certificado"):
        fetch(allowed(server, "bueno.test"), Request("GET", f"https://bueno.test:{server.port}/"))

    assert server.requests == []


# --- Lo que responde


@pytest.mark.parametrize(
    "reply",
    [
        redirect("http://169.254.169.254/"),
        Reply(302, {"Location": "/otra"}),
        Reply(304),
        Reply(headers={"Content-Encoding": "gzip"}, body=b"x"),
    ],
)
def test_redirections_and_compression_are_not_accepted(upstream: Upstream, reply: Reply) -> None:
    upstream.reply(reply)
    upstream.always(chat())

    with pytest.raises(Unsafe):
        fetch(allowed(upstream), ask(upstream, Authorization=Secret(VALUE)))

    assert len(upstream.requests) == 1


def test_an_endless_answer_is_cut(upstream: Upstream) -> None:
    upstream.reply(endless_stream())

    with pytest.raises(Unsafe, match="100000 bytes"):
        fetch(allowed(upstream, max_response=100_000), ask(upstream))

    assert upstream.disconnected.wait(5)


def test_leaving_early_cuts_the_provider(upstream: Upstream) -> None:
    upstream.reply(endless_stream(), chat("Hola"))
    outbound = allowed(upstream)

    async def run() -> int:
        async with outbound.send(ask(upstream), QUICK) as reply:
            async for _ in reply.body:
                break
        async with outbound.send(ask(upstream), QUICK) as reply:  # la reserva sigue sana
            status = reply.status
        await outbound.aclose()
        return status

    assert anyio.run(run) == 200
    assert upstream.disconnected.wait(5)


def test_a_stream_arrives_as_it_is_produced(upstream: Upstream) -> None:
    upstream.reply(slow(chat_stream("uno", "dos"), pause=0.3))
    outbound = allowed(upstream)

    async def run() -> float:
        async with outbound.send(ask(upstream), QUICK) as reply:
            first = b""
            async for part in reply.body:
                if not first:
                    first, start = part, anyio.current_time()
        await outbound.aclose()
        assert b"uno" in first
        assert b"dos" not in first
        return anyio.current_time() - start

    assert anyio.run(run) > 0.6


# --- Qué pudo cobrarse


def test_a_failure_before_sending_is_not_connected(names: dict[str, list[str]]) -> None:
    names["vacio.test"] = []

    for host in ("nadie.test", "vacio.test"):
        with pytest.raises(NotConnected, match="no se encuentra"):
            fetch(Outbound(), Request("GET", f"https://{host}/"))


def test_a_closed_port_is_not_connected() -> None:
    with running() as server:
        port = server.port

    with pytest.raises(NotConnected):
        fetch(
            Outbound(frozenset({f"127.0.0.1:{port}"})),
            Request("GET", f"http://127.0.0.1:{port}/"),
            timeouts=Timeouts(connect=0.5, idle=1),
        )


def test_the_name_lookup_counts_as_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def lookup(host: str, port: int) -> list[str]:
        await anyio.sleep(5)
        return []

    monkeypatch.setattr(net, "lookup", lookup)

    with pytest.raises(NotConnected, match="a tiempo"):
        fetch(Outbound(), Request("GET", "https://x.test/"), timeouts=Timeouts(0.05, 5))


def test_silence_and_cuts_could_have_been_charged(upstream: Upstream) -> None:
    upstream.reply(slow(chat(), delay=5), slow(chat_stream(), pause=5), cut_stream("uno"))
    upstream.always(chat())

    for expected in (TimedOut, TimedOut, Interrupted):
        with pytest.raises(Interrupted) as failure:
            fetch(allowed(upstream), ask(upstream), timeouts=Timeouts(5, 0.2))
        assert type(failure.value) is expected

    assert len(upstream.requests) == 3  # ninguna se repitió


# --- Nada se filtra


def test_a_credential_never_shows(upstream: Upstream, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    account = {"Openai-Organization": VALUE}
    upstream.reply(Reply(headers=account), Reply(302, account), cut_stream(VALUE))
    request = Request(
        "POST",
        f"{upstream.url}/v1?key={VALUE}",
        {"Authorization": Secret(f"Bearer {VALUE}")},
        VALUE.encode(),
    )

    fetch(allowed(upstream), request)
    failures = []
    for _ in range(2):
        with pytest.raises(NetworkError) as failure:
            fetch(allowed(upstream), request)
        failures.append(failure.value)

    assert upstream.requests[0].headers["authorization"] == f"Bearer {VALUE}"
    assert VALUE not in caplog.text
    assert not any(VALUE in f"{failure} {failure!r}" for failure in failures)
    assert VALUE not in repr(request.headers)
    assert VALUE not in repr(Request("POST", "https://x.test/", {}, VALUE.encode()))


@pytest.mark.parametrize("value", [f"{VALUE}\n", f"{VALUE}\r\nX-Otra: 1", f"ñ{VALUE}", ""])
def test_a_broken_credential_is_explained_without_showing_it(
    upstream: Upstream, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    caplog.set_level(logging.DEBUG)

    with pytest.raises(Blocked, match="Authorization") as failure:
        fetch(allowed(upstream), ask(upstream, Authorization=Secret(value)))

    assert VALUE not in f"{failure.value} {caplog.text}"
    assert upstream.requests == []


@pytest.mark.parametrize("name", ["Host", "content-length", "Transfer-Encoding", "X Y", "X\r\n"])
def test_an_adapter_cannot_replace_the_headers_of_this_layer(upstream: Upstream, name: str) -> None:
    with pytest.raises(ValueError, match="cabecera"):
        fetch(allowed(upstream), ask(upstream, **{name: "1"}))

    assert upstream.requests == []
