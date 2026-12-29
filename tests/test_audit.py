"""T1-12: todo cambio administrativo deja su hecho (SECURITY.md, A-18)."""

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import transaction
from serving import CREDENTIAL, an_instance  # noqa: F401
from terminal import kronllm

from access import services as access
from access.keys import create_key, revoke_key
from access.services import AccessError, NewUser, create_owner, recover_owner
from audit.models import AppendOnly, AuditEvent
from audit.services import Actor, acting, events, record
from catalog import services as catalog
from catalog.services import CatalogError, save_alias, save_provider, use_revision
from config import cli
from core.master_key import load
from core.master_key import read as load_key
from core.secret import Secret
from installation import services as installation
from installation.services import (
    InvalidCode,
    install_with_code,
    issue_code,
    prepare,
    rotate_master_key,
)
from tenancy.models import Organization

# Con transacciones de verdad: dentro de la de una prueba, olvidar la propia no se notaría.
pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
PASSWORD = "caballo-grapa-bateria"
OWNER = NewUser("ana@example.com", PASSWORD, "Ana")
URL = "https://llm.example.com/v1"


def new(done: Callable[[], object]) -> list[AuditEvent]:
    """Los hechos que deja ``done``. Ninguno lleva un secreto, tampoco cifrado."""
    known = {event.pk for event in events()}
    done()
    found = [event for event in events() if event.pk not in known]
    text = str([vars(event) for event in found])
    for secret in (CREDENTIAL, PASSWORD, OWNER.email, "k1."):
        assert secret not in text
    return found


def told(done: Callable[[], object]) -> list[tuple[str, str, dict[str, Any]]]:
    return [(event.action, event.target, event.details) for event in new(done)]


def test_the_catalog_says_what_changed_and_only_that(mine: Organization) -> None:
    def save(**options: Any) -> Callable[[], object]:
        options = {"base_url": URL, "credential": Secret(CREDENTIAL), **options}
        return lambda: save_provider(mine, "propio", "openai-compatible", **options)

    [created, sealed] = new(save())
    assert (created.action, created.target) == ("provider.create", "propio")
    assert created.details == {"kind": "openai-compatible", "base_url": URL, "boundary": "external"}
    assert (sealed.action, sealed.target) == ("credential.set", "propio")
    assert {created.organization_id, sealed.organization_id} == {mine.pk}
    # Repetir ``apply`` no cambia nada y tampoco deja rastro.
    assert told(save()) == []
    assert told(save(credential=Secret("otra"))) == [("credential.set", "propio", {})]
    moved = told(save(base_url=f"{URL}/otra"))
    assert [action for action, *_ in moved] == ["provider.update", "credential.set"]
    # T2-01: cambiar la frontera también es un cambio, sin tocar la credencial.
    [(action, _, details)] = told(save(base_url=f"{URL}/otra", boundary="local"))
    assert (action, details["boundary"]) == ("provider.update", "local")

    def alias(model: str) -> Callable[[], object]:
        return lambda: save_alias(mine, "nuevo", provider="propio", model=model)

    details = {"provider": "propio", "model": "uno", "revision": 1}
    assert told(alias("uno")) == [("alias.create", "nuevo", details)]
    assert told(alias("uno")) == []
    changed = details | {"model": "dos", "revision": 2}
    assert told(alias("dos")) == [("alias.update", "nuevo", changed)]

    # T2-09: declarar o quitar una capacidad también es un cambio, y se dice cuál.
    def declare() -> object:
        return save_alias(
            mine, "nuevo", provider="propio", model="dos", capabilities={"tools": False}
        )

    [(_, _, said)] = told(declare)
    assert said["capabilities"] == ["tools=false"]
    [(_, _, said)] = told(alias("dos"))
    assert said["capabilities"] == []

    # T3-01: varios destinos se dicen uno por línea, y volver a una revisión también consta.
    def several() -> object:
        return save_alias(
            mine,
            "nuevo",
            destinations=[
                {"provider": "propio", "model": "uno"},
                {"provider": "propio", "model": "dos", "priority": 2, "weight": 3},
            ],
        )

    [(action, _, said)] = told(several)
    assert (action, said["revision"]) == ("alias.update", 5)
    assert said["destinations"] == [
        "propio/uno priority=1 weight=1",
        "propio/dos priority=2 weight=3",
    ]
    assert told(lambda: use_revision(mine, "nuevo", 1)) == [("alias.use", "nuevo", {"revision": 1})]
    assert told(lambda: use_revision(mine, "nuevo", 1)) == []


def test_keys(mine: Organization) -> None:
    keys: list[str] = []

    def create() -> None:
        _, key = create_key(mine, "app", aliases=["local"], lifetime=timedelta(days=1))
        keys.append(key.reveal())

    [created] = new(create)
    identifier = keys[0].rpartition("_")[0]
    assert (created.action, created.target) == ("api_key.create", identifier)
    assert (created.details["name"], created.details["aliases"]) == ("app", ["local"])
    assert created.details["local_only"] == 0
    assert created.details["expires_at"] > created.created_at.isoformat()
    assert keys[0] not in str(vars(created))

    revoke = [("api_key.revoke", identifier, {"name": "app"})]
    assert told(lambda: revoke_key(mine, keys[0])) == revoke
    assert told(lambda: revoke_key(mine, keys[0])) == []


def test_the_owner_and_the_code(mine: Organization) -> None:
    codes: list[str] = []
    assert told(lambda: codes.append(issue_code()[0])) == [("setup_code.issue", "", {})]

    def wrong() -> None:
        with pytest.raises(InvalidCode):
            install_with_code("0000", OWNER)

    assert new(wrong) == []
    [created] = new(lambda: install_with_code(codes[0], OWNER))
    assert (created.action, created.actor) == ("owner.create", Actor.SETUP_CODE)
    assert created.organization_id is None
    [recovered] = new(lambda: recover_owner(OWNER.email, PASSWORD + "-otra"))
    assert (recovered.action, recovered.target) == ("owner.recover", created.target)


def test_the_master_key(mine: Organization, settings: Any) -> None:
    before = load(settings.KRONLLM).current.id
    found = told(rotate_master_key)
    after = load(settings.KRONLLM).current.id
    assert found == [
        ("master_key.rotate", after, {"credentials": 2}),
        ("master_key.retire", before, {}),
    ]
    assert told(prepare) == []


# --- O los dos, o ninguno


def test_without_its_event_there_is_no_change(
    mine: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Todo servicio que anota lo hace en la transacción de su cambio."""
    _, key = create_key(mine, "app")
    code, _ = issue_code()
    other = create_owner(NewUser("eva@example.com", PASSWORD))

    def rows() -> list[Any]:
        from access.models import ApiKey, User
        from catalog.models import Alias, Provider
        from installation.models import Installation

        owned = (Provider, Alias, ApiKey)
        found = [list(kind.objects.in_organization(mine).values()) for kind in owned]
        return [*found, list(User.objects.values()), list(Installation.objects.values())]

    before = rows()

    def fail(*_: object, **__: object) -> None:
        raise RuntimeError("sin auditoría")

    from access import keys

    for module in (access, keys, catalog, installation):
        monkeypatch.setattr(module, "record", fail)
    changes: list[Callable[[], object]] = [
        lambda: save_provider(mine, "nuevo", "openai-compatible", base_url=URL),
        lambda: save_alias(mine, "nuevo", provider="nube", model="m"),
        lambda: create_key(mine, "otra"),
        lambda: revoke_key(mine, key.reveal()),
        issue_code,
        lambda: install_with_code(code, OWNER),
        lambda: recover_owner(other.email, PASSWORD + "-otra"),
    ]
    for change in changes:
        with pytest.raises(RuntimeError, match="sin auditoría"):
            change()
        assert rows() == before


def test_a_change_undone_leaves_nothing(mine: Organization) -> None:
    def fails() -> None:
        with pytest.raises(CatalogError):
            save_alias(mine, "x", provider="no existe", model="m")
        with pytest.raises(AccessError):
            revoke_key(mine, "nada")
        with transaction.atomic():
            save_provider(mine, "x", "openai-compatible", base_url=URL)
            transaction.set_rollback(True)

    assert new(fails) == []


def test_it_needs_a_transaction() -> None:
    with pytest.raises(RuntimeError, match="transacción"):
        record("x.y")


# --- Solo se añade


def test_an_event_does_not_change_nor_disappear(mine: Organization) -> None:
    event = next(events())
    with pytest.raises(AppendOnly):
        event.save()
    with pytest.raises(AppendOnly):
        event.delete()
    for name in ("update", "delete", "bulk_create", "bulk_update", "update_or_create"):
        with pytest.raises(AppendOnly):
            getattr(AuditEvent.objects.all(), name)()


# --- Quién


def test_nobody_is_blamed_without_knowing(mine: Organization) -> None:
    def create() -> None:
        create_key(mine, "app")

    [unknown] = new(create)
    with acting(Actor.TERMINAL):
        [terminal] = new(create)
    assert (unknown.actor, terminal.actor) == ("unknown", "terminal")
    assert new(create)[0].actor == "unknown"


def test_the_order_writes_one_line_each(
    mine: Organization,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("os.umask", lambda _: 0)
    assert cli.main(["keys", "create", "Mi aplicación"]) == 0
    key = capsys.readouterr().out.strip()

    assert cli.main(["audit"]) == 0

    output = capsys.readouterr().out
    lines = [json.loads(line) for line in output.splitlines()]
    assert len(lines) == AuditEvent.objects.count()
    last = lines[-1]
    assert (last["actor"], last["action"]) == ("terminal", "api_key.create")
    assert (last["target"], last["organization"]) == (key.rpartition("_")[0], str(mine.pk))
    assert last["details"]["name"] == "Mi aplicación"
    assert key not in output
    assert CREDENTIAL not in output


def test_a_restored_copy_says_so_and_with_which_key(tmp_path: Path) -> None:
    """En otro proceso: restaurar cambia toda la base, también la de esta suite si fuera aquí."""
    before, after = tmp_path / "antes", tmp_path / "despues"
    before.mkdir()
    after.mkdir()
    for data, arguments in (
        (before, ("migrate",)),
        (before, ("backup", tmp_path / "copia")),
        (after, ("restore", tmp_path / "copia", "--key", before / "master.key")),
    ):
        assert kronllm(data, *arguments)[0] == 0

    *_, last = map(json.loads, kronllm(after, "audit")[1].splitlines())

    key = load_key(before / "master.key").current.id
    assert (last["actor"], last["action"], last["target"]) == ("terminal", "backup.restore", key)
