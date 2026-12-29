"""T1-07: claves de API (SECURITY.md, A-03, A-07, A-08 y A-25)."""

import logging
import re
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db import IntegrityError, OperationalError, connection, connections, transaction
from django.utils import timezone
from simultaneous import simultaneous

import tenancy.live
from access import keys
from access.keys import Caller, create_key, list_keys, load_keys, revoke_key
from access.models import ApiKey
from access.services import AccessError
from catalog.services import save_alias, save_provider
from config import cli
from core.boundary import Boundary
from tenancy.live import Live, Unavailable
from tenancy.models import Organization
from tenancy.services import default_organization, default_project

pytestmark = pytest.mark.django_db
DAY = timedelta(days=1)


@pytest.fixture
def mine() -> Organization:
    return default_organization()


def new(organization: Organization, **options: Any) -> tuple[ApiKey, str]:
    row, key = create_key(organization, "app", **options)
    return row, key.reveal()


def find(text: str) -> Caller | None:
    return load_keys().find(text)


# --- La clave


def test_a_key_opens_and_says_who_it_is(mine: Organization) -> None:
    row, key = new(mine)

    caller = find(key)

    assert re.fullmatch(r"kllm_[0-9a-z]{12}_[0-9A-Za-z]{43}", key)
    assert caller == Caller(row.pk, mine.pk, default_project(mine).pk, str(row), None)
    assert new(mine)[1] != key


def test_a_key_is_long_enough_to_store_a_fast_hash() -> None:
    assert len(set(keys.SECRET_ALPHABET)) ** keys.SECRET_LENGTH >= 2**256


def test_only_its_fingerprint_is_stored(
    mine: Organization, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    row, shown = create_key(mine, "app")
    secret = shown.reveal().rpartition("_")[2]

    stored = ApiKey.objects.in_organization(mine).values().get()
    caller = find(shown.reveal())

    assert secret not in f"{stored} {row!r} {shown!r} {caller} {vars(load_keys())} {caplog.text}"


def altered(key: str) -> list[str]:
    head, identifier, secret = key.split("_")
    other = "a" if secret[-1] != "a" else "b"
    return [
        f"{head}_{identifier}_{secret[:-1]}{other}",
        f"{head}_{'0' * 12}_{secret}",
        f"{head}_{identifier}_{secret}\n",
        f" {key}",
        key.upper(),
        key[:-1],
        f"{key}a",
        identifier,
        secret,
        "",
        "kllm_",
        "' OR 1=1 --",
        f"{head}_{identifier}_{'é' * 43}",
        f"{head}_{chr(0x661) * 12}_{secret}",
        "\0" * 60,
        "k" * 1_000_000,
    ]


def test_a_wrong_key_opens_nothing(mine: Organization) -> None:
    _, key = new(mine)

    assert [text[:80] for text in altered(key) if find(text) is not None] == []


# --- Permisos

LOCAL, EXTERNAL = Boundary.LOCAL, Boundary.EXTERNAL


def test_a_limited_key_only_uses_its_aliases(mine: Organization) -> None:
    everything, some = find(new(mine)[1]), find(new(mine, aliases=["b", "a", "b"])[1])

    assert everything is not None
    assert everything.may_use("cualquiera", EXTERNAL)
    assert some is not None
    names = ("a", "b", "c", "A", "")
    assert [name for name in names if some.may_use(name, EXTERNAL)] == ["a", "b"]


def test_an_empty_list_is_not_everything(mine: Organization) -> None:
    with pytest.raises(AccessError, match="al menos un alias"):
        new(mine, aliases=[])

    # Aunque alguien la vacíe en la base.
    row, key = new(mine, aliases=["a"])
    ApiKey.objects.in_organization(mine).filter(pk=row.pk).update(aliases=[])
    caller = find(key)
    assert caller is not None
    assert not caller.may_use("a", LOCAL)


def test_a_local_key_never_reaches_an_external_destination(mine: Organization) -> None:
    """T2-01: ni con todos los alias, ni con uno que nombre expresamente (ADR-10)."""
    local, limited = (
        find(new(mine, local_only=True)[1]),
        find(new(mine, aliases=["a"], local_only=True)[1]),
    )

    assert local is not None
    assert limited is not None
    assert (local.may_use("a", LOCAL), local.may_use("a", EXTERNAL)) == (True, False)
    assert (limited.may_use("a", LOCAL), limited.may_use("a", EXTERNAL)) == (True, False)
    assert not limited.may_use("b", LOCAL)


def test_each_key_belongs_to_its_organization(mine: Organization) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    default_project(mine).__class__.objects.create(
        organization=other, name="Suyo", slug="default", is_default=True
    )
    theirs, key = new(other)

    caller = find(key)
    assert caller is not None
    assert caller.organization_id == other.pk
    assert theirs not in list_keys(mine)
    with pytest.raises(AccessError):
        revoke_key(mine, str(theirs))
    assert find(key) == caller


# --- Caducar y revocar


def test_a_key_expires_on_time_without_reading_again(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, key = new(mine, lifetime=DAY)
    known, now = load_keys(), timezone.now()
    assert known.find(key) is not None
    assert row.state == "activa"

    monkeypatch.setattr(timezone, "now", lambda: now + DAY)

    assert known.find(key) is None
    assert find(key) is None
    assert row.state == "caducada"


@pytest.mark.parametrize("lifetime", [timedelta(), -DAY, 4000 * DAY])
def test_an_impossible_lifetime_is_rejected(mine: Organization, lifetime: timedelta) -> None:
    with pytest.raises(AccessError, match="días"):
        new(mine, lifetime=lifetime)


@pytest.mark.parametrize("name", ["", " a", "a\n", "a\tb", "a\0", "a" * 64])
def test_a_wrong_name_is_rejected(mine: Organization, name: str) -> None:
    with pytest.raises(AccessError, match="nombre"):
        create_key(mine, name)


def test_revoking_closes_only_that_key(mine: Organization) -> None:
    (first, one), (second, two) = new(mine), new(mine)

    revoked = revoke_key(mine, str(first)).revoked_at
    assert revoke_key(mine, first.identifier).revoked_at == revoked
    assert (find(one), find(two) is None) == (None, False)

    revoke_key(mine, two)  # la clave entera, que es lo que aparece cuando se filtra
    assert find(two) is None
    assert {row.state for row in list_keys(mine)} == {"revocada"}
    assert str(second) != str(first)


@pytest.mark.parametrize("text", ["", "app", "kllm_", "0" * 12, "kllm_" + "0" * 12])
def test_revoking_an_unknown_key_says_so(mine: Organization, text: str) -> None:
    new(mine)

    with pytest.raises(AccessError, match="keys list"):
        revoke_key(mine, text)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_revocation_takes_effect_within_five_seconds(mine: Organization) -> None:
    """Con el reloj de verdad y revocando desde otra conexión, como otro proceso."""
    row, key = new(mine)
    live = Live(load_keys)
    assert live.get().find(key) is not None

    [result] = simultaneous(1, lambda _: revoke_key(default_organization(), str(row)))
    assert not isinstance(result, Exception)
    start = time.monotonic()
    while live.get().find(key) is not None:
        assert time.monotonic() - start < 5
        time.sleep(0.05)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_keys_are_read_only_when_they_are_old(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, reads = [1000.0], []
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def counted() -> keys.Keys:
        reads.append(clock[0])
        return load_keys()

    live = Live(counted)
    for moment in (1000.0, 1001.9, 1002.0, 1002.1, 9000.0):
        clock[0] = moment
        live.get()

    assert reads == [1000.0, 1002.0, 9000.0]


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_without_database_the_last_keys_still_work(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, key = new(mine)
    monkeypatch.setattr(tenancy.live, "REFRESH", 0)
    down = True

    def load() -> keys.Keys:
        if down:
            raise OperationalError
        return load_keys()

    live = Live(load)
    with pytest.raises(Unavailable):
        live.get()
    down = False
    live.get()
    assert live.last_resort() is None
    down = True
    assert live.get().find(key) is not None
    # Quien no quiera esperar a otro intento fallido puede usar lo último.
    assert (last := live.last_resort()) is not None
    assert last.find(key) is not None
    revoke_key(mine, key)
    down = False
    assert live.get().find(key) is None
    assert live.last_resort() is None


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="corta una conexión de PostgreSQL")
def test_a_broken_connection_is_replaced(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, key = new(mine)
    monkeypatch.setattr(tenancy.live, "REFRESH", 0)
    live = Live(load_keys)
    live.get()
    pid = connection.connection.info.backend_pid

    def cut(_: int) -> None:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(%s)", [pid])
        revoke_key(default_organization(), str(row))

    assert simultaneous(1, cut) == [None]
    for _ in range(2):  # como mucho se pierde una lectura
        caller = live.get().find(key)
    assert caller is None


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_many_threads_share_one_reading(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, key = new(mine)
    reads = []

    def counted() -> keys.Keys:
        reads.append(1)
        time.sleep(0.1)
        return load_keys()

    live = Live(counted)
    callers = simultaneous(10, lambda _: live.get().find(key))

    assert len(reads) == 1
    assert all(isinstance(caller, Caller) for caller in callers)


def test_the_database_itself_enforces_the_rules(mine: Organization) -> None:
    row, _ = new(mine)

    with pytest.raises(IntegrityError), transaction.atomic():
        ApiKey.objects.create(organization=mine, project=row.project, identifier=row.identifier)


# --- Terminal

type Order = Callable[..., tuple[int, str, str]]


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Order:
    monkeypatch.setattr("os.umask", lambda _: 0)

    def run(*arguments: str) -> tuple[int, str, str]:
        code = cli.main(["keys", *arguments])
        return code, *capsys.readouterr()

    return run


def test_create_writes_the_key_and_nothing_else(order: Order) -> None:
    code, output, notice = order("create", "Mi aplicación")

    assert code == 0
    assert find(output.removesuffix("\n")) is not None
    assert output.strip() not in notice
    assert "todos los alias  no caduca" in notice


def test_a_key_is_limited_to_local_from_the_terminal(order: Order) -> None:
    code, output, notice = order("create", "app", "--local")

    caller = find(output.strip())
    assert (code, caller is not None and caller.local_only) == (0, True)
    assert "todos los alias, solo locales" in notice
    assert "solo locales" in order("list")[1]


def test_a_key_is_limited_from_the_terminal(order: Order, mine: Organization) -> None:
    assert "ninguno todavía" in order("create", "app", "--alias", "asistente")[2]
    save_provider(mine, "x", "openai-compatible", base_url="https://llm.example.com/v1")
    for name in ("asistente", "resumen"):
        save_alias(mine, name, provider="x", model="m")

    code, output, error = order("create", "app", "--alias", "asistente", "--alias", "asistnte")
    assert (code, output, "Existen: asistente, resumen" in error) == (1, "", True)
    assert not list_keys(mine).exists()

    code, output, notice = order("create", "app", "--alias", "asistente", "--days", "30")
    caller = find(output.strip())
    assert caller is not None
    assert caller.aliases == frozenset({"asistente"})
    assert "caduca el" in notice


def test_list_and_revoke_from_the_terminal(order: Order) -> None:
    assert order("list")[:2] == (0, "")
    key = order("create", "app")[1].strip()
    identifier = key.rpartition("_")[0]

    listed = order("list")[1]
    assert (identifier in listed, "activa" in listed, key in listed) == (True, True, False)
    assert order("revoke", identifier) == (0, f"Clave revocada: {identifier} (app).\n", "")
    assert "revocada" in order("list")[1]
    assert order("revoke", "nada")[0] == 1


@pytest.mark.parametrize("days", ["0", "-1", "9999", "9" * 30])
def test_wrong_days_are_explained(order: Order, days: str) -> None:
    code, output, error = order("create", "app", f"--days={days}")

    assert (code, output, "Traceback" in error) == (1, "", False)
