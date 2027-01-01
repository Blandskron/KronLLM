"""T1-02: toda fila de un cliente tiene organización y ninguna consulta la olvida (A-07)."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import IntegrityError, connection, models, transaction
from django.db.models import ProtectedError
from django.test.utils import CaptureQueriesContext

from access.models import AdminToken, AttemptCounter, User
from audit.models import AuditEvent
from installation.models import Installation
from tenancy.models import Lease, Organization, OrganizationOwned, Project
from tenancy.scope import UnscopedQuery
from tenancy.services import default_organization, default_project

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.django_db

# Tablas que no son de ningún cliente. Añadir una exige decir aquí por qué.
PLATFORM: set[type[models.Model]] = {
    Organization,
    User,  # una persona puede estar en varias; su lugar en cada una es un rol (Membership)
    Session,  # es de una persona
    AdminToken,  # como la sesión: vale lo que valga su cuenta en cada organización
    AttemptCounter,  # cuenta antes de saber quién es
    Installation,  # de la instancia
    Lease,  # quién hace los trabajos de la instancia
    AuditEvent,  # también anota lo de la instancia, y sobrevive a lo que describe
    # Vienen con «django.contrib.auth» y no se usan: aquí los permisos los decide «access».
    *(Group, Permission, ContentType),
}
# Código que cruza organizaciones a propósito.
ACROSS: set[str] = {
    "tenancy/scope.py",
    "access/keys.py",  # la clave es la que dice de qué organización viene la petición
    "catalog/live.py",  # la copia en memoria sirve a todas; «Routes» acota al buscar
    "catalog/services.py",  # la clave maestra es una para toda la instancia
    "usage/recorder.py",  # un lote lleva peticiones de varias, cada una con la suya
    "usage/budgets.py",  # como el lote: cada presupuesto y reserva, por su clave primaria
    "catalog/webhooks.py",  # la clave maestra es una para toda la instancia
    "access/policy.py",  # como las claves: cada una lleva los mínimos de su organización
    "usage/retention.py",  # el plazo es de la instancia
    "console/views.py",  # de quién es miembro una cuenta, antes de saber su organización
}


@pytest.fixture
def other() -> Organization:
    return Organization.objects.create(name="Otra", slug="otra")


def test_there_is_always_one_of_each() -> None:
    organization = default_organization()

    assert default_project(organization).organization == organization
    assert Organization.objects.count() == 1


def test_every_table_belongs_to_an_organization() -> None:
    owned = [model for model in apps.get_models() if model not in PLATFORM]

    assert Project in owned
    for model in owned:
        assert issubclass(model, OrganizationOwned), f"{model.__name__}: ¿de qué organización es?"
        field = model._meta.get_field("organization")
        assert (field.null, field.related_model) == (False, Organization)
        with pytest.raises(UnscopedQuery):
            model._default_manager.all()


UNSCOPED: dict[str, Callable[[], object]] = {
    "all": lambda: Project.objects.all(),
    "filter": lambda: Project.objects.filter(slug="default"),
    "get": lambda: Project.objects.get(slug="default"),
    "count": lambda: Project.objects.count(),
    "exists": lambda: Project.objects.exists(),
    "update": lambda: Project.objects.update(name="x"),
    "get_or_create": lambda: Project.objects.get_or_create(slug="x"),
    "bulk_create": lambda: Project.objects.bulk_create([]),
    "raw": lambda: Project.objects.raw("SELECT 1"),
    "values": lambda: Project.objects.values("id"),
    "sin organización": lambda: Project.objects.in_organization(None),  # type: ignore[arg-type]
    "otra cosa": lambda: Project.objects.in_organization(Project()),
    "sin guardar": lambda: Project.objects.in_organization(Organization()),
    "inversa": lambda: getattr(default_organization(), "projects").all(),  # noqa: B009
}


@pytest.mark.parametrize("query", UNSCOPED.values(), ids=UNSCOPED)
def test_a_query_without_scope_fails(query: Callable[[], object]) -> None:
    with pytest.raises(UnscopedQuery):
        query()


def test_a_scoped_query_only_sees_its_own(other: Organization) -> None:
    theirs = Project.objects.create(organization=other, name="Suyo", slug="default")
    mine = default_organization()

    assert list(Project.objects.in_organization(other)) == [theirs]
    assert theirs not in Project.objects.in_organization(mine)
    with CaptureQueriesContext(
        connection,
    ) as queries:
        list(Project.objects.in_organization(mine))
    assert "organization_id" in queries[0]["sql"].partition("WHERE")[2]


def rejected(change: Callable[[], Any]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        change()


def test_the_database_itself_enforces_the_rules(other: Organization) -> None:
    create = Project.objects.create
    rejected(lambda: create(name="Sin dueño", slug="a"))
    rejected(lambda: create(organization=default_organization(), name="Repetido", slug="default"))
    rejected(lambda: create(organization=other, name="Mayúsculas", slug="Uno"))
    rejected(lambda: Organization.objects.create(name="Mayúsculas", slug="Dos"))
    rejected(lambda: Organization.objects.create(name="Segunda", slug="dos", is_default=True))
    create(organization=other, name="Uno", slug="uno", is_default=True)
    rejected(lambda: create(organization=other, name="Dos", slug="dos", is_default=True))


def test_an_organization_with_data_is_not_deleted() -> None:
    with pytest.raises(ProtectedError):
        default_organization().delete()


def test_crossing_organizations_is_listed() -> None:
    modules = {path.parent.name for path in ROOT.glob("[!.]*/__init__.py")}
    found = {
        path.relative_to(ROOT).as_posix()
        for module in modules
        for path in (ROOT / module).rglob("*.py")
        # El gestor base se salta la regla igual que «across_organizations».
        if re.search(r"across_organizations|_base_manager|\.cursor\(", path.read_text("utf-8"))
    }

    assert found == ACROSS


def test_migrations_are_up_to_date() -> None:
    call_command("makemigrations", check=True, dry_run=True, verbosity=0)
