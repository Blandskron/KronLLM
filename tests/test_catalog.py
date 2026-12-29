"""T1-05: proveedores, credenciales y alias (SECURITY.md, A-01, A-02, A-04 y A-07).

Los proveedores son simulados y locales: ninguna prueba sale de este equipo.
"""

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.db import connection as database
from django.db.migrations.executor import MigrationExecutor
from simultaneous import simultaneous
from upstream import Reply, Upstream, cut_stream, error, redirect, slow

from catalog import connection, services
from catalog.connection import Outcome, check_connection
from catalog.models import Alias, Credential, Destination, Provider, Revision
from catalog.services import (
    CatalogError,
    open_credential,
    published,
    read_credential,
    revisions,
    save_alias,
    save_provider,
    use_revision,
)
from config import cli
from core import master_key
from core.master_key import MasterKeyError, MasterKeyMissing
from core.net import Timeouts
from core.secret import Secret
from core.settings import load
from installation.services import InstallationError, prepare, rotate_master_key
from tenancy.models import Organization
from tenancy.services import default_organization

VALUE = "sk-semilla-que-no-debe-salir"
KEY = Secret(VALUE)
URL = "https://llm.example.com/v1"
pytestmark = pytest.mark.django_db


@pytest.fixture
def configure(tmp_path: Path, settings: Any) -> Callable[..., None]:
    """Una instancia con su propia clave maestra."""

    def build(**environment: str) -> None:
        settings.KRONLLM = load({"KRONLLM_DATA_DIR": str(tmp_path), **environment})

    build()
    master_key.create(settings.KRONLLM)
    return build


@pytest.fixture(autouse=True)
def mine(configure: object, db: None) -> Organization:
    return default_organization()


def opened(provider: Provider) -> str | None:
    found = open_credential(provider)
    return None if found is None else found.reveal()


# --- Proveedores


def test_a_known_provider_brings_its_address(mine: Organization) -> None:
    openai = save_provider(mine, "openai", "openai", credential=KEY)
    groq = save_provider(mine, "groq", "groq", credential=KEY)

    assert openai.base_url == "https://api.openai.com/v1"
    assert groq.base_url == "https://api.groq.com/openai/v1"
    assert opened(openai) == VALUE


def test_saving_again_changes_it_without_repeating_it(mine: Organization) -> None:
    first = save_provider(mine, "x", "openai-compatible", base_url=URL, credential=KEY)
    again = save_provider(mine, "x", "openai-compatible", base_url=f"{URL}/")
    assert (again.pk, again.base_url, opened(again)) == (first.pk, URL, VALUE)

    save_provider(mine, "x", "openai-compatible", base_url=URL, credential=Secret("otra"))
    assert opened(again) == "otra"
    assert Credential.objects.in_organization(mine).count() == 1


@pytest.mark.parametrize(
    ("name", "kind", "options", "message"),
    [
        ("X", "openai", {}, "minúsculas"),
        ("ñ", "openai", {}, "minúsculas"),
        ("a" * 64, "openai", {}, "minúsculas"),
        ("x\n", "openai", {}, "minúsculas"),
        (VALUE.upper(), "openai", {}, "minúsculas"),
        ("x", VALUE, {}, "openai-compatible"),
        ("x", "openai", {}, "necesita credencial"),
        ("x", "ollama", {}, "necesita su dirección"),
        ("x", "ollama", {"base_url": "http://ollama:11434/v1"}, "KRONLLM_PRIVATE_PROVIDERS"),
        ("x", "ollama", {"base_url": f"https://u:{VALUE}@a.test/v1"}, "contraseña"),
        ("x", "ollama", {"base_url": f"https://a.test/v1?key={VALUE}"}, "parámetros"),
        ("x", "ollama", {"base_url": f"https://a.test/{'a' * 500}"}, "500"),
        ("x", "ollama", {"base_url": VALUE}, "https://servidor/ruta"),
    ],
)
def test_a_mistake_is_explained_without_repeating_it(
    mine: Organization, name: str, kind: str, options: dict[str, str], message: str
) -> None:
    with pytest.raises(CatalogError, match=message) as failure:
        save_provider(mine, name, kind, base_url=options.get("base_url"))

    assert VALUE not in str(failure.value)
    assert VALUE.upper() not in str(failure.value)
    assert not Provider.objects.in_organization(mine).exists()


# --- Credenciales


def test_a_credential_is_stored_sealed_and_never_shown(
    mine: Organization, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    provider = save_provider(mine, "openai", "openai", credential=KEY)
    row = Credential.objects.in_organization(mine).get()

    assert row.sealed.startswith("k1.")
    assert VALUE not in f"{vars(row)} {row!r} {row} {vars(provider)} {open_credential(provider)!r}"
    assert VALUE not in caplog.text


def test_a_credential_does_not_follow_a_new_address(mine: Organization) -> None:
    """Cambiar la dirección no puede servir para que otro servidor reciba la guardada."""
    save_provider(mine, "x", "openai", credential=KEY)

    with pytest.raises(CatalogError, match="volver a dar"):
        save_provider(mine, "x", "openai-compatible", base_url="https://otro.example.com/v1")
    provider = save_provider(
        mine, "x", "openai-compatible", base_url="https://otro.example.com/v1", credential=KEY
    )

    assert opened(provider) == VALUE


def test_the_database_cannot_redirect_a_credential(mine: Organization) -> None:
    """Quien pueda escribir en la base, pero no tenga la clave maestra, no la desvía."""
    good = save_provider(mine, "x", "openai", credential=KEY)
    evil = save_provider(mine, "y", "openai-compatible", base_url="https://otro.example.com/v1")

    rows = Provider.objects.in_organization(mine).filter(pk=good.pk)
    rows.update(base_url="https://otro.example.com/v1")
    with pytest.raises(CatalogError, match="no se puede abrir"):
        open_credential(rows.get())
    Credential.objects.in_organization(mine).update(provider=evil)
    with pytest.raises(CatalogError, match="no se puede abrir"):
        open_credential(evil)


@pytest.mark.parametrize("content", [VALUE, f"{VALUE}\n", f"\ufeff{VALUE}\r\n", f"  {VALUE} "])
def test_a_credential_is_read_from_a_file(tmp_path: Path, content: str) -> None:
    file = tmp_path / "clave"
    file.write_bytes(content.encode())

    assert read_credential(file).reveal() == VALUE


@pytest.mark.parametrize(
    "content",
    [
        *(b"", b"\n", f"{VALUE}\n{VALUE}".encode(), f"CLAVE= {VALUE}".encode(), b"a" * 9000),
        *(VALUE.encode("utf-16"), f"ñ{VALUE}".encode(), f"{VALUE}\0".encode()),
    ],
)
def test_a_wrong_credential_file_is_explained(tmp_path: Path, content: bytes) -> None:
    file = tmp_path / VALUE
    with pytest.raises(CatalogError, match="no se puede leer") as missing:
        read_credential(file)
    file.write_bytes(content)
    with pytest.raises(CatalogError, match="el archivo de la credencial debe") as wrong:
        read_credential(file)

    assert VALUE not in f"{missing.value} {wrong.value}"


# --- Alias


def test_an_alias_leads_to_one_model_and_can_change(mine: Organization) -> None:
    save_provider(mine, "groq", "groq", credential=KEY)
    save_provider(mine, "otro", "openai-compatible", base_url=URL)
    first = save_alias(mine, "asistente", provider="groq", model="openai/gpt-oss-120b")
    again = save_alias(mine, "asistente", provider="otro", model="hf.co/x/y:Q4_K_M")

    assert first.pk == again.pk
    (found,) = published(Alias.objects.in_organization(mine).get())
    assert (found.provider.name, found.model) == ("otro", "hf.co/x/y:Q4_K_M")
    assert Alias.objects.in_organization(mine).get().revision == 2


def test_an_alias_can_lead_to_several_models(mine: Organization) -> None:
    """T3-01: cada cambio publica una revisión, y se puede volver a una anterior."""
    save_provider(mine, "a", "openai-compatible", base_url=URL)
    save_provider(mine, "b", "openai-compatible", base_url=f"{URL}/b")
    save_alias(mine, "x", provider="a", model="m")
    several = [
        {"provider": "a", "model": "m", "tools": False},
        {"provider": "b", "model": "n", "priority": 2, "weight": 5},
    ]
    alias = save_alias(mine, "x", destinations=several)

    first, second = published(alias)
    assert (first.provider.name, first.priority, first.capabilities) == ("a", 1, {"tools": False})
    assert (second.provider.name, second.model, second.priority, second.weight) == ("b", "n", 2, 5)
    assert save_alias(mine, "x", destinations=several).revision == 2
    assert [(n, current) for n, current, _ in revisions(mine, "x")] == [(2, True), (1, False)]

    back = use_revision(mine, "x", 1)
    assert (back.revision, [d.model for d in published(back)]) == (1, ["m"])
    with pytest.raises(CatalogError, match="Tiene: 1, 2"):
        use_revision(mine, "x", 3)
    # Publicar otra vez lo mismo que la revisión 2 crea la 3: la historia no se reescribe.
    assert save_alias(mine, "x", destinations=several).revision == 3


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_existing_aliases_keep_their_model_in_revision_one() -> None:
    """T3-01: la migración no cambia adónde lleva ningún alias."""
    before, after = [("catalog", "0003_capabilities")], [("catalog", "0004_destinations")]
    executor = MigrationExecutor(database)
    executor.migrate(before)
    old = executor.loader.project_state(before).apps
    organization = old.get_model("tenancy", "Organization").objects.get(slug="default")
    provider = old.get_model("catalog", "Provider").objects.create(
        organization=organization, name="p", kind="openai-compatible", base_url=URL
    )
    old.get_model("catalog", "Alias").objects.create(
        organization=organization, name="a", provider=provider, model="m", capabilities={"x": 1}
    )

    executor = MigrationExecutor(database)
    executor.migrate(after)
    MigrationExecutor(database).migrate(MigrationExecutor(database).loader.graph.leaf_nodes())

    alias = Alias.objects.across_organizations().get(name="a")
    (only,) = published(alias)
    assert (alias.revision, only.provider.name, only.model) == (1, "p", "m")
    assert (only.priority, only.weight, only.capabilities) == (1, 1, {"x": 1})


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({}, "provider y model, o destinations"),
        ({"destinations": []}, "al menos un destino"),
        (
            {"provider": "a", "model": "m", "destinations": [{"provider": "a", "model": "m"}]},
            "van dentro de cada destino",
        ),
        ({"destinations": [{"provider": "a", "model": "m"}] * 2}, "destino repetido"),
        ({"destinations": [{"provider": "a", "model": "m", "priority": 0}]}, "entre 1 y 100"),
        ({"destinations": [{"provider": "a", "model": "m", "weight": 1001}]}, "entre 1 y 1000"),
        ({"destinations": [{"provider": "a", "model": "m", "x": 1}]}, "no admite x"),
        ({"destinations": [{"provider": "a"}]}, "provider y model son textos"),
        ({"destinations": ["a"]}, "es una tabla"),
        (
            {
                "destinations": [
                    {"provider": "a", "model": "m"},
                    {"provider": "b", "model": "m", "tools": 1},
                ]
            },
            "destino 2: tools es true o false",
        ),
        ({"destinations": [{"provider": "nadie", "model": "m"}]}, "ningún proveedor"),
    ],
)
def test_a_wrong_destination_is_explained(
    mine: Organization, options: dict[str, Any], message: str
) -> None:
    save_provider(mine, "a", "openai-compatible", base_url=URL)
    save_provider(mine, "b", "openai-compatible", base_url=f"{URL}/b")
    with pytest.raises(CatalogError, match=message):
        save_alias(mine, "x", **options)


def test_mixing_local_and_external_is_declared(mine: Organization) -> None:
    """ADR-10: un alias que puede salir de la red propia lo dice."""
    save_provider(mine, "casa", "openai-compatible", base_url=URL, boundary="local")
    save_provider(mine, "nube", "openai-compatible", base_url=f"{URL}/b")
    both: list[dict[str, object]] = [
        {"provider": "casa", "model": "m"},
        {"provider": "nube", "model": "m", "priority": 2},
    ]

    with pytest.raises(CatalogError, match="allow_external = true"):
        save_alias(mine, "x", destinations=both)
    alias = save_alias(mine, "x", destinations=both, allow_external=True)
    assert len(published(alias)) == 2
    # Lo mismo sin permiso es otra revisión, y no se puede publicar.
    with pytest.raises(CatalogError, match="allow_external"):
        save_alias(mine, "x", destinations=both)


@pytest.mark.parametrize(
    ("name", "provider", "model"),
    [("A", "x", "m"), ("a", "nadie", "m"), ("a", "x", ""), ("a", "x", "m m"), ("a", "x", "m\n")],
)
def test_a_wrong_alias_is_rejected(
    mine: Organization, name: str, provider: str, model: str
) -> None:
    save_provider(mine, "x", "openai-compatible", base_url=URL)

    with pytest.raises(CatalogError):
        save_alias(mine, name, provider=provider, model=model)


def test_another_organization_sees_nothing(mine: Organization) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    save_provider(mine, "x", "openai", credential=KEY)

    with pytest.raises(CatalogError, match="ningún proveedor"):
        save_alias(other, "a", provider="x", model="m")
    with pytest.raises(CatalogError, match="ningún proveedor"):
        check_connection(other, "x")
    theirs = save_provider(other, "x", "openai-compatible", base_url=URL)
    assert open_credential(theirs) is None


def test_the_database_itself_enforces_the_rules(mine: Organization) -> None:
    provider = save_provider(mine, "x", "openai-compatible", base_url=URL)
    save_alias(mine, "a", provider="x", model="m")

    def rejected(change: Callable[[], object]) -> None:
        with pytest.raises(IntegrityError), transaction.atomic():
            change()

    rejected(lambda: Provider.objects.create(organization=mine, name="x"))
    rejected(lambda: Provider.objects.create(organization=mine, name="X"))
    for name in ("a", "A"):
        rejected(
            lambda name=name: Alias.objects.create(  # type: ignore[misc]
                organization=mine, name=name
            )
        )
    rejected(provider.delete)
    # T3-01: una revisión no se repite, ni un destino en ella, y prioridad y peso empiezan en 1.
    alias = Alias.objects.in_organization(mine).get()
    revision = Revision.objects.in_organization(mine).get()
    rejected(lambda: Revision.objects.create(organization=mine, alias=alias, number=1))

    def destination(model: str, priority: int = 1, weight: int = 1) -> Callable[[], object]:
        return lambda: Destination.objects.create(
            organization=mine,
            revision=revision,
            provider=provider,
            model=model,
            priority=priority,
            weight=weight,
        )

    rejected(destination("m"))
    rejected(destination("n", priority=0))
    rejected(destination("n", weight=0))


# --- Probar la conexión


@pytest.fixture
def simulated(configure: Callable[..., None], mine: Organization, upstream: Upstream) -> Upstream:
    configure(KRONLLM_PRIVATE_PROVIDERS=f"127.0.0.1:{upstream.port}")
    address = f"{upstream.url}/v1"
    save_provider(mine, "x", "openai-compatible", base_url=address, credential=KEY)
    return upstream


def listing(*models: object) -> Reply:
    data = [{"id": model, "object": "model"} for model in models]
    return Reply(body=json.dumps({"object": "list", "data": data}).encode())


def test_a_good_provider_tells_its_models(mine: Organization, simulated: Upstream) -> None:
    simulated.reply(listing("uno", "dos/tres:4", "con\nsalto"))

    found = check_connection(mine, "x")

    assert (found.outcome, set(found.models)) == (Outcome.OK, {"uno", "dos/tres:4"})
    [request] = simulated.requests
    assert (request.method, request.path) == ("GET", "/v1/models")
    assert request.headers["authorization"] == f"Bearer {VALUE}"


def test_without_credential_none_is_sent(mine: Organization, simulated: Upstream) -> None:
    save_provider(mine, "y", "ollama", base_url=f"{simulated.url}/v1")
    simulated.reply(Reply(body=b'{"object": "list", "data": null}'))

    assert check_connection(mine, "y").outcome == Outcome.OK
    assert "authorization" not in simulated.requests[0].headers


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (error(401), Outcome.CREDENTIAL),
        (error(403), Outcome.CREDENTIAL),
        (error(404), Outcome.ADDRESS),
        (error(429), Outcome.UNAVAILABLE),
        (error(500), Outcome.UNAVAILABLE),
        (redirect("http://169.254.169.254/"), Outcome.ADDRESS),
        (Reply(body=b"<html>"), Outcome.ADDRESS),
        (Reply(body=b"{}"), Outcome.ADDRESS),
        (Reply(body=b'{"data": [{"id": 1}]}'), Outcome.ADDRESS),
        (Reply(body=b'{"data": "' + b"a" * 5_000_000 + b'"}'), Outcome.ADDRESS),
        (Reply(401, body=VALUE.encode()), Outcome.CREDENTIAL),
        (cut_stream(VALUE), Outcome.UNAVAILABLE),
    ],
)
def test_a_bad_answer_says_what_to_look_at(
    mine: Organization, simulated: Upstream, reply: Reply, outcome: Outcome
) -> None:
    simulated.reply(reply)

    found = check_connection(mine, "x")

    assert found.outcome == outcome
    assert VALUE not in repr(found)
    assert len(simulated.requests) == 1


def test_silence_ends(
    mine: Organization, simulated: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    simulated.reply(slow(listing(), delay=3), slow(listing(), delay=3))
    monkeypatch.setattr(connection, "TIMEOUTS", Timeouts(5, 0.1))
    assert check_connection(mine, "x").outcome == Outcome.UNAVAILABLE

    monkeypatch.setattr(connection, "TIMEOUTS", Timeouts(5, 5))
    monkeypatch.setattr(connection, "TOTAL", 0.1)
    assert "0.1 segundos" in check_connection(mine, "x").detail


def test_nobody_there_and_an_unauthorized_network(
    configure: Callable[..., None], mine: Organization
) -> None:
    configure(KRONLLM_PRIVATE_PROVIDERS="127.0.0.1:1")
    save_provider(mine, "x", "ollama", base_url="http://127.0.0.1:1/v1")
    assert check_connection(mine, "x").outcome == Outcome.UNREACHABLE

    configure()  # se retira el permiso después de registrarlo
    found = check_connection(mine, "x")
    assert (found.outcome, "KRONLLM_PRIVATE_PROVIDERS" in found.detail) == (Outcome.ADDRESS, True)


# --- Clave maestra


def test_a_lost_key_is_not_replaced_if_there_are_credentials(
    mine: Organization, settings: Any
) -> None:
    """Sin propietario todavía: otra clave dejaría ilegible lo guardado (ADR-24)."""
    save_provider(mine, "x", "openai", credential=KEY)
    settings.KRONLLM.master_key_file.unlink()

    with pytest.raises(MasterKeyMissing):
        prepare()
    assert not settings.KRONLLM.master_key_file.exists()


def keys(settings: Any) -> list[str]:
    return [key.id for key in master_key.load(settings.KRONLLM).keys]


def test_rotating_reseals_everything_and_retires_the_old_key(
    mine: Organization, settings: Any
) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    providers = [save_provider(owner, "x", "openai", credential=KEY) for owner in (mine, other)]
    [before] = keys(settings)

    assert rotate_master_key()

    [after] = keys(settings)
    assert after != before
    for provider in providers:
        assert opened(provider) == VALUE


def test_an_interrupted_rotation_is_finished_by_repeating_it(
    mine: Organization, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = save_provider(mine, "x", "openai", credential=KEY)
    [before] = keys(settings)

    def cut(*_: object) -> None:
        raise RuntimeError

    for name in ("renew_credentials", "retire"):
        with monkeypatch.context() as patch:
            patch.setattr(services if name == "renew_credentials" else master_key, name, cut)
            with pytest.raises(RuntimeError):
                rotate_master_key()
        assert keys(settings)[1:] == [before]
        assert opened(provider) == VALUE

    rotate_master_key()
    assert len(keys(settings)) == 1
    assert opened(provider) == VALUE


def test_the_old_key_stays_while_something_uses_it(
    mine: Organization, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_provider(mine, "x", "openai", credential=KEY)
    monkeypatch.setattr(services, "renew_credentials", lambda: 1)

    with pytest.raises(InstallationError, match="repite"):
        rotate_master_key()
    assert len(keys(settings)) == 2


def test_an_unreadable_credential_stops_the_rotation(mine: Organization, settings: Any) -> None:
    save_provider(mine, "rota", "openai", credential=KEY)
    [before] = keys(settings)
    Credential.objects.in_organization(mine).update(sealed=f"k1.{'0' * 12}.{'A' * 40}")

    with pytest.raises(CatalogError, match="«rota»"):
        rotate_master_key()
    assert before in keys(settings)

    save_provider(mine, "rota", "openai", credential=KEY)
    assert rotate_master_key()


def test_an_external_key_is_rotated_outside(
    configure: Callable[..., None], mine: Organization, settings: Any, tmp_path: Path
) -> None:
    provider = save_provider(mine, "x", "openai", credential=KEY)
    old = settings.KRONLLM.master_key_file.read_bytes()
    configure(KRONLLM_MASTER_KEY_FILE=str(tmp_path / "master.key"))
    with pytest.raises(MasterKeyError, match="externa"):
        rotate_master_key()

    new = b"kronllm-master-1:" + b"A" * 43 + b"=\n"
    settings.KRONLLM.master_key_file.write_bytes(new + old)
    assert not rotate_master_key()
    settings.KRONLLM.master_key_file.write_bytes(new)
    assert opened(provider) == VALUE


def test_the_order_rotates(
    mine: Organization, settings: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    save_provider(mine, "x", "openai", credential=KEY)

    assert cli.main(["rotate-master-key"]) == 0
    assert "Haz otra copia" in capsys.readouterr().out

    settings.KRONLLM.master_key_file.unlink()
    assert cli.main(["rotate-master-key"]) == 1
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_changes_during_a_rotation_are_not_lost(mine: Organization, settings: Any) -> None:
    def change(number: int) -> object:
        if number % 5 == 0:
            return rotate_master_key()
        return save_provider(mine, f"p{number % 3}", "openai", credential=Secret(f"clave-{number}"))

    results = simultaneous(15, change)

    assert [result for result in results if isinstance(result, Exception)] == []
    assert len(keys(settings)) == 1
    providers = Provider.objects.in_organization(mine)
    assert providers.count() == 3
    assert all((opened(provider) or "").startswith("clave-") for provider in providers)
