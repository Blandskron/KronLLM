"""T4-01: roles y permisos (SECURITY.md, A-12). Una sola decisión, que deniega por defecto."""

import json
from collections.abc import Callable
from itertools import product

import pytest
from django.db import IntegrityError, transaction

from access.members import (
    TERMINAL,
    Denied,
    NoSuchUser,
    NotAMember,
    Terminal,
    allowed,
    grant,
    members,
    revoke,
)
from access.members import permissions as held_by
from access.models import Membership, User
from access.permissions import (
    EVERYTHING,
    GRANTS,
    ORGANIZATION,
    Permission,
    Role,
    allows,
    held,
    may_grant,
    may_remove,
)
from audit.models import AuditEvent
from config import cli
from tenancy.models import Organization
from tenancy.services import default_organization

pytestmark = pytest.mark.django_db
PASSWORD = "una contraseña bastante larga"


# --- La tabla, sola


def test_each_role_holds_less_than_the_one_above() -> None:
    assert GRANTS[Role.VIEWER] < GRANTS[Role.DEVELOPER] < GRANTS[Role.ADMIN] == ORGANIZATION
    assert Permission.PLATFORM not in ORGANIZATION
    assert ORGANIZATION | {Permission.PLATFORM} == EVERYTHING


@pytest.mark.parametrize("role", [None, "", "owner", "platform.owner", "ADMIN", "admin "])
def test_what_is_not_a_role_holds_nothing(role: str | None) -> None:
    assert held(owner=False, active=True, role=role) == frozenset()


def test_an_inactive_account_holds_nothing_not_even_an_owner() -> None:
    assert held(owner=True, active=False, role="admin") == frozenset()


@pytest.mark.parametrize("permission", ["platform.manage", "organization.read", None, 1, "*"])
def test_only_a_known_permission_is_allowed(permission: object) -> None:
    assert allows(EVERYTHING, permission) is isinstance(permission, Permission)


@pytest.mark.parametrize(("mine", "wanted", "current"), list(product(Role, Role, [None, *Role])))
def test_nobody_grants_what_they_do_not_have(
    mine: Role, wanted: Role, current: Role | None
) -> None:
    own = GRANTS[mine]
    expected = (
        Permission.MEMBERS in own
        and GRANTS[wanted] <= own
        and (current is None or GRANTS[current] <= own)
    )
    assert may_grant(own, wanted, current) is expected


def test_a_platform_role_cannot_be_granted() -> None:
    assert not may_grant(EVERYTHING, "platform.owner", None)
    assert not may_grant(EVERYTHING, "owner", None)


def test_removing_also_needs_to_hold_what_the_other_holds() -> None:
    assert may_remove(GRANTS[Role.ADMIN], "admin")
    assert not may_remove(GRANTS[Role.DEVELOPER], "viewer")
    assert not may_remove(GRANTS[Role.ADMIN], "desconocido")


# --- Con la base


def account(email: str, *, owner: bool = False, active: bool = True) -> User:
    return User.objects.create_user(email, PASSWORD, is_owner=owner, is_active=active)


@pytest.fixture
def mine() -> Organization:
    return default_organization()


@pytest.fixture
def other() -> Organization:
    return Organization.objects.create(name="Otra", slug="otra")


def test_without_a_role_nothing_is_allowed(mine: Organization) -> None:
    nobody = account("nadie@example.com")

    assert held_by(nobody, mine) == frozenset()
    assert not any(allowed(nobody, permission, mine) for permission in Permission)
    assert not allowed(User(email="sin-guardar@example.com"), Permission.READ, mine)


def test_a_role_counts_only_in_its_organization(mine: Organization, other: Organization) -> None:
    ana = account("ana@example.com")
    grant(TERMINAL, mine, "ana@example.com", "admin")

    assert held_by(ana, mine) == ORGANIZATION
    assert held_by(ana, other) == frozenset()
    assert not allowed(ana, Permission.PLATFORM)
    assert not allowed(ana, Permission.READ)  # sin organización, nada que no sea de la instancia


def test_the_owner_and_the_terminal_can_everything(mine: Organization, other: Organization) -> None:
    owner = account("propietaria@example.com", owner=True)

    everyone: list[User | Terminal] = [owner, TERMINAL]
    for who, place in product(everyone, [mine, other]):
        assert held_by(who, place) == EVERYTHING
    assert allowed(owner, Permission.PLATFORM)
    deactivated = account("antigua@example.com", owner=True, active=False)
    assert not allowed(deactivated, Permission.PLATFORM)


def test_an_admin_gives_what_they_have_and_not_more(mine: Organization) -> None:
    admin = account("admin@example.com")
    account("dev@example.com")
    grant(TERMINAL, mine, "admin@example.com", "admin")

    grant(admin, mine, "dev@example.com", "developer")
    grant(admin, mine, "dev@example.com", "admin")

    assert members(admin, mine) == [("admin@example.com", "admin"), ("dev@example.com", "admin")]


def test_a_developer_cannot_give_or_take_roles(mine: Organization) -> None:
    dev = account("dev@example.com")
    account("otro@example.com")
    grant(TERMINAL, mine, "dev@example.com", "developer")
    grant(TERMINAL, mine, "otro@example.com", "viewer")

    for attempt in (
        lambda: grant(dev, mine, "otro@example.com", "viewer"),
        lambda: grant(dev, mine, "dev@example.com", "admin"),
        lambda: revoke(dev, mine, "otro@example.com"),
    ):
        with pytest.raises(Denied):
            attempt()
    assert Membership.objects.in_organization(mine).get(user=dev).role == "developer"


def test_an_admin_of_one_organization_is_nobody_in_another(
    mine: Organization, other: Organization
) -> None:
    admin = account("admin@example.com")
    account("victima@example.com")
    grant(TERMINAL, mine, "admin@example.com", "admin")
    grant(TERMINAL, other, "victima@example.com", "viewer")

    for attempt in (
        lambda: grant(admin, other, "admin@example.com", "admin"),
        lambda: revoke(admin, other, "victima@example.com"),
        lambda: members(admin, other),
    ):
        with pytest.raises(Denied):
            attempt()


def test_an_unknown_role_or_account_is_refused(mine: Organization) -> None:
    account("baja@example.com", active=False)
    with pytest.raises(NoSuchUser):
        grant(TERMINAL, mine, "nadie@example.com", "viewer")
    with pytest.raises(NoSuchUser):
        grant(TERMINAL, mine, "baja@example.com", "viewer")
    with pytest.raises(Exception, match="rol desconocido"):
        grant(TERMINAL, mine, "baja@example.com", "owner")


def test_revoking_takes_everything_away(mine: Organization) -> None:
    ana = account("ana@example.com")
    grant(TERMINAL, mine, "ANA@example.com", "viewer")

    revoke(TERMINAL, mine, "ana@example.com")

    assert held_by(ana, mine) == frozenset()
    with pytest.raises(NotAMember):
        revoke(TERMINAL, mine, "ana@example.com")


def test_each_change_is_audited_with_who_did_it(mine: Organization) -> None:
    admin = account("admin@example.com")
    ana = account("ana@example.com")
    grant(TERMINAL, mine, "admin@example.com", "admin")
    grant(admin, mine, "ana@example.com", "viewer")
    revoke(admin, mine, "ana@example.com")

    found = list(AuditEvent.objects.filter(action__startswith="member.").order_by("id"))

    assert [(event.action, event.target) for event in found] == [
        ("member.grant", str(admin.pk)),
        ("member.grant", str(ana.pk)),
        ("member.revoke", str(ana.pk)),
    ]
    assert [event.details.get("by") for event in found] == [
        "terminal",
        str(admin.pk),
        str(admin.pk),
    ]
    assert all(event.organization_id == mine.pk for event in found)
    assert "@" not in json.dumps([event.details for event in found])


def test_one_role_per_organization_and_only_known_ones(mine: Organization) -> None:
    ana = account("ana@example.com")
    Membership.objects.create(organization=mine, user=ana, role="viewer")
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(organization=mine, user=ana, role="admin")
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(
            organization=Organization.objects.create(name="T", slug="t"), user=ana, role="owner"
        )


# --- Terminal

type Order = Callable[..., tuple[int, str, str]]


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Order:
    monkeypatch.setattr("os.umask", lambda _: 0)

    def run(*arguments: str) -> tuple[int, str, str]:
        code = cli.main(["members", *arguments])
        return code, *capsys.readouterr()

    return run


def test_members_from_the_terminal(order: Order) -> None:
    account("ana@example.com")

    assert order("list")[0] == 0
    assert order("grant", "ana@example.com", "developer")[:2] == (
        0,
        "ana@example.com es developer en default.\n",
    )
    assert order("list")[1] == "ana@example.com  developer\n"
    assert order("revoke", "ana@example.com")[0] == 0
    code, _, notice = order("grant", "nadie@example.com", "viewer")
    assert (code, notice) == (1, "kronllm: [access] no hay ninguna cuenta activa con ese correo\n")
