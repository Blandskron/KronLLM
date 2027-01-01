"""T4-02: varias organizaciones y proyectos (SECURITY.md, A-07).

La prueba de cruce recorre todas las rutas de ``/v1`` y todos los listados de la terminal con dos
organizaciones llenas: ninguna ve nada de la otra.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from serving import CREDENTIAL, Client, Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat, embeddings

from access.keys import Caller, create_key
from access.members import TERMINAL, grant
from access.models import User
from access.services import AccessError
from catalog.prices import Price, save_price
from catalog.services import save_alias, save_provider
from config import cli
from core.secret import Secret
from protocol.model import Usage
from tenancy.models import Organization, Project
from tenancy.services import (
    TenancyError,
    create_organization,
    create_project,
    organization,
    organizations,
    project,
    projects,
)
from usage.recorder import Ended, Spent, _row, store
from usage.services import By, totals

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def test_an_organization_comes_with_its_main_project(mine: Organization) -> None:
    found = create_organization("ventas", "Ventas")

    assert [row.slug for row in organizations()] == ["default", "ventas"]
    assert [(row.slug, row.is_default) for row in projects(found)] == [("default", True)]
    assert organization("ventas") == found
    assert organization(None) == mine


@pytest.mark.parametrize("slug", ["", "Ventas", "-a", "a-", "con espacio", "a" * 64, "ñ"])
def test_a_wrong_identifier_is_explained(mine: Organization, slug: str) -> None:
    with pytest.raises(TenancyError, match="minúsculas"):
        create_organization(slug)
    with pytest.raises(TenancyError, match="minúsculas"):
        create_project(mine, slug)


def test_names_are_not_repeated_and_unknown_ones_say_where_to_look(mine: Organization) -> None:
    create_organization("ventas")
    create_project(mine, "web")
    with pytest.raises(TenancyError, match="ya hay una organización"):
        create_organization("ventas")
    with pytest.raises(TenancyError, match="ya hay un proyecto"):
        create_project(mine, "web")
    with pytest.raises(TenancyError, match="orgs list"):
        organization("nadie")
    with pytest.raises(TenancyError, match="projects list"):
        project(mine, "nadie")
    assert project(organization("ventas"), None).is_default


def test_a_key_belongs_to_a_project_of_its_organization(mine: Organization) -> None:
    web = create_project(mine, "web")
    other = create_organization("ventas")
    row, _ = create_key(mine, "app", project=web)
    assert row.project == web
    with pytest.raises(AccessError, match="otra organización"):
        create_key(mine, "app", project=projects(other)[0])


def requested(organization: Organization, project: Project | None = None) -> None:
    key, _ = create_key(organization, "app", project=project)
    caller = Caller(key.pk, organization.pk, key.project_id, str(key), None)
    names = ("asistente", "nube") if organization.is_default else ("ajeno-alias", "ajeno")
    spent = Spent(caller, "chat", *names, "m", usage=Usage(input=1, output=1))
    store([_row(spent, Ended(uuid4(), datetime.now(UTC), 200, "", 1.0, None))])


def test_usage_adds_by_project(mine: Organization) -> None:
    web = create_project(mine, "web")
    requested(mine, web)
    requested(mine, web)
    requested(mine)

    assert [(row.name, row.requests) for row in totals(mine, 1, By.PROJECT)] == [
        ("default", 1),
        ("web", 2),
    ]


# --- La prueba de cruce


def filled(upstream: Upstream) -> Organization:
    """Otra organización con algo de todo, y nombres que no se repiten en la primera."""
    other = create_organization("ajena")
    url = f"{upstream.url}/v1"
    save_provider(other, "ajeno", "openai", base_url=url, credential=Secret(CREDENTIAL))
    save_alias(other, "ajeno-alias", provider="ajeno", model="ajeno-modelo")
    create_project(other, "ajeno-proyecto")
    since = datetime(2026, 1, 1, tzinfo=UTC)
    found = Price("ajeno", "ajeno-modelo", "EUR", 1, 1, None, None, source="ajeno", since=since)
    save_price(other, found)
    User.objects.create_user("ajena@example.com", "una contraseña bastante larga")
    grant(TERMINAL, other, "ajena@example.com", "viewer")
    requested(other)
    return other


def test_from_another_organization_no_route_answers(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    other = filled(upstream)
    upstream.always(chat())
    client = serve()
    _, theirs = create_key(other, "app")
    stranger = Client(client.port, theirs.reveal())

    for who, wrong, right in (
        (client, "ajeno-alias", "asistente"),
        (stranger, "asistente", "ajeno-alias"),
    ):
        names = {model["id"] for model in who.send("GET", "/v1/models").json()["data"]}
        assert wrong not in names
        assert right in names
        assert who.send("GET", f"/v1/models/{wrong}").status == 404
        assert who.ask(wrong).status == 404
        asked = {"model": wrong, "input": "uno"}
        assert who.send("POST", "/v1/embeddings", asked).status == 404
    assert upstream.requests == []
    upstream.always(embeddings([0.5]))
    assert (
        stranger.send("POST", "/v1/embeddings", {"model": "ajeno-alias", "input": "x"}).status
        == 200
    )


type Order = Callable[..., tuple[int, str, str]]


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Order:
    monkeypatch.setattr("os.umask", lambda _: 0)

    def run(*arguments: str) -> tuple[int, str, str]:
        code = cli.main(list(arguments))
        return code, *capsys.readouterr()

    return run


LISTINGS = [
    ("keys", "list"),
    ("projects", "list"),
    ("prices",),
    ("members", "list"),
    ("usage", "--json"),
    ("usage", "--each"),
    ("usage", "--by", "provider"),
    ("doctor", "--json"),
]


def test_from_another_organization_no_listing_shows_anything(
    order: Order, mine: Organization, upstream: Upstream, tmp_path: Path
) -> None:
    other = filled(upstream)
    requested(mine)
    _, theirs = create_key(other, "su-app")
    marks = ("ajen", str(other.pk), theirs.reveal().rpartition("_")[0])

    for listing in LISTINGS:
        output = "".join(order(*listing)[1:])
        assert not any(mark in output for mark in marks), listing
        found = "".join(order("--org", "ajena", *listing)[1:])
        assert "asistente" not in found, listing
        assert "nube" not in found, listing
    assert "ajeno-proyecto" in order("--org", "ajena", "projects", "list")[1]
    assert "ajena@example.com" in order("--org", "ajena", "members", "list")[1]
    assert "EUR" in order("--org", "ajena", "prices")[1]
    assert order("alias", "revisions", "ajeno-alias")[0] == 1
    assert order("--org", "ajena", "alias", "revisions", "ajeno-alias")[0] == 0


def test_organizations_and_projects_from_the_terminal(order: Order, mine: Organization) -> None:
    assert order("orgs", "create", "ventas", "--name", "Ventas")[0] == 0
    assert order("orgs", "list")[1] == "default  Principal  (de la instalación)\nventas  Ventas\n"
    assert order("--org", "ventas", "projects", "create", "web")[0] == 0
    assert (
        order("--org", "ventas", "projects", "list")[1]
        == "default  Principal  (principal)\nweb  web\n"
    )
    code, _, _ = order("--org", "ventas", "keys", "create", "app", "--project", "web")
    assert code == 0
    assert "proyecto web" in order("--org", "ventas", "keys", "list")[1]
    code, _, notice = order("--org", "nadie", "keys", "list")
    assert (code, notice.split("]")[0]) == (1, "kronllm: [tenancy")
    assert order("keys", "create", "app", "--project", "web")[0] == 1  # web es de ventas
    assert json.loads(order("--org", "ventas", "doctor", "--json")[1])
